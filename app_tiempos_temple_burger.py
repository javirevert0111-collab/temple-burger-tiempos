
# app_tiempos_temple_burger.py
# Herramienta simple para asignar pedidos a franjas/slots de producción.
# Ejecutar con:
#   pip install streamlit pandas
#   streamlit run app_tiempos_temple_burger.py

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, date, time, timedelta
from typing import Dict, List, Optional, Tuple
import pandas as pd
import streamlit as st


# -----------------------------
# Utilidades de tiempo
# -----------------------------

def parse_hhmm(value: str) -> time:
    return datetime.strptime(value.strip(), "%H:%M").time()


def dt_from_time(t: time) -> datetime:
    return datetime.combine(date.today(), t)


def hhmm(dt: datetime | time | None) -> str:
    if dt is None:
        return ""
    if isinstance(dt, time):
        return dt.strftime("%H:%M")
    return dt.strftime("%H:%M")


def ceil_to_slot(moment: datetime, service_start: datetime, slot_minutes: int) -> datetime:
    """Redondea hacia arriba al siguiente slot desde service_start."""
    if moment <= service_start:
        return service_start

    delta_min = int((moment - service_start).total_seconds() // 60)
    remainder = delta_min % slot_minutes

    if remainder == 0:
        return service_start + timedelta(minutes=delta_min)

    return service_start + timedelta(minutes=delta_min + (slot_minutes - remainder))


def generate_slots(start: time, end: time, slot_minutes: int) -> List[datetime]:
    start_dt = dt_from_time(start)
    end_dt = dt_from_time(end)

    slots = []
    current = start_dt
    while current <= end_dt:
        slots.append(current)
        current += timedelta(minutes=slot_minutes)

    return slots


# -----------------------------
# Modelo de datos
# -----------------------------

@dataclass
class Order:
    order_id: int
    client: str
    entry_time: str
    mode: str  # "FIFO" o "HORA CONCRETA"
    requested_time: str
    items_text: str
    notes: str = ""

    @property
    def items(self) -> List[str]:
        # Ejemplo válido: "1C, 2C, 3, 5C"
        raw = self.items_text.replace(";", ",").split(",")
        return [x.strip().upper() for x in raw if x.strip()]

    @property
    def burger_count(self) -> int:
        return len(self.items)

    @property
    def combo_count(self) -> int:
        return sum(1 for item in self.items if "C" in item.upper())


@dataclass
class Allocation:
    order_id: int
    client: str
    assigned_slot: Optional[datetime]
    kitchen_start: Optional[datetime]
    burger_count: int
    combo_count: int
    status: str
    warning: str = ""


# -----------------------------
# Motor de asignación
# -----------------------------

def find_first_slot_with_capacity(
    occupancy: Dict[datetime, List[str]],
    slots: List[datetime],
    start_slot: datetime,
    needed: int,
    capacity: int,
) -> Optional[datetime]:
    """Busca la primera franja con hueco suficiente para meter el pedido completo sin partirlo."""
    for slot in slots:
        if slot < start_slot:
            continue
        free = capacity - len(occupancy[slot])
        if free >= needed:
            return slot
    return None


def allocate_orders(
    orders: List[Order],
    slots: List[datetime],
    service_start: time,
    slot_minutes: int,
    capacity_per_slot: int,
    lead_time_minutes: int,
) -> Tuple[Dict[datetime, List[str]], List[Allocation]]:
    """Asigna pedidos.
    Regla:
    - Pedidos con hora concreta reservan primero.
    - FIFO entra en la primera franja desde su hora de entrada con hueco suficiente.
    - Un pedido nunca se parte entre franjas.
    """
    occupancy: Dict[datetime, List[str]] = {slot: [] for slot in slots}
    allocations_by_id: Dict[int, Allocation] = {}

    service_start_dt = dt_from_time(service_start)

    scheduled = [o for o in orders if o.mode == "HORA CONCRETA"]
    fifo = [o for o in orders if o.mode == "FIFO"]

    # 1) Reservar pedidos con hora concreta
    scheduled.sort(key=lambda o: (o.requested_time or "99:99", o.order_id))

    for order in scheduled:
        needed = order.burger_count
        if needed <= 0:
            allocations_by_id[order.order_id] = Allocation(
                order.order_id, order.client, None, None, 0, 0, "ERROR", "Pedido sin hamburguesas."
            )
            continue

        requested_dt = dt_from_time(parse_hhmm(order.requested_time))
        target_slot = ceil_to_slot(requested_dt, service_start_dt, slot_minutes)

        assigned = None
        warning = ""

        if target_slot in occupancy and capacity_per_slot - len(occupancy[target_slot]) >= needed:
            assigned = target_slot
        else:
            assigned = find_first_slot_with_capacity(
                occupancy, slots, target_slot, needed, capacity_per_slot
            )
            if assigned:
                warning = f"No cabía en {hhmm(target_slot)}. Reubicado a {hhmm(assigned)}."

        if assigned is None:
            allocations_by_id[order.order_id] = Allocation(
                order.order_id, order.client, None, None, needed, order.combo_count, "SIN HUECO",
                "No hay franja disponible con capacidad suficiente."
            )
            continue

        for item in order.items:
            occupancy[assigned].append(f"{order.client} {item}")

        kitchen_start = assigned - timedelta(minutes=lead_time_minutes)
        allocations_by_id[order.order_id] = Allocation(
            order.order_id, order.client, assigned, kitchen_start, needed, order.combo_count, "ASIGNADO", warning
        )

    # 2) Asignar FIFO por orden de entrada
    fifo.sort(key=lambda o: (o.entry_time or "00:00", o.order_id))

    for order in fifo:
        needed = order.burger_count
        if needed <= 0:
            allocations_by_id[order.order_id] = Allocation(
                order.order_id, order.client, None, None, 0, 0, "ERROR", "Pedido sin hamburguesas."
            )
            continue

        entry_dt = dt_from_time(parse_hhmm(order.entry_time))
        start_slot = ceil_to_slot(entry_dt, service_start_dt, slot_minutes)

        assigned = find_first_slot_with_capacity(
            occupancy, slots, start_slot, needed, capacity_per_slot
        )

        if assigned is None:
            allocations_by_id[order.order_id] = Allocation(
                order.order_id, order.client, None, None, needed, order.combo_count, "SIN HUECO",
                "No hay franja disponible con capacidad suficiente."
            )
            continue

        for item in order.items:
            occupancy[assigned].append(f"{order.client} {item}")

        kitchen_start = assigned - timedelta(minutes=lead_time_minutes)
        allocations_by_id[order.order_id] = Allocation(
            order.order_id, order.client, assigned, kitchen_start, needed, order.combo_count, "ASIGNADO"
        )

    # Devolver asignaciones en orden original
    allocations = [allocations_by_id[o.order_id] for o in sorted(orders, key=lambda x: x.order_id)]
    return occupancy, allocations


def build_slot_grid(
    occupancy: Dict[datetime, List[str]],
    slots: List[datetime],
    capacity: int,
) -> pd.DataFrame:
    rows = []

    for slot in slots:
        items = occupancy[slot]
        row = {
            "Franja": hhmm(slot),
            "Ocupadas": len(items),
            "Libres": capacity - len(items),
            "Combos": sum(1 for x in items if "C" in x.upper()),
        }

        for i in range(capacity):
            row[f"SL{i+1}"] = items[i] if i < len(items) else ""

        rows.append(row)

    return pd.DataFrame(rows)


def build_allocations_table(allocations: List[Allocation]) -> pd.DataFrame:
    rows = []
    for a in allocations:
        rows.append({
            "Pedido": a.order_id,
            "Cliente": a.client,
            "Burgers": a.burger_count,
            "Combos": a.combo_count,
            "Entrega asignada": hhmm(a.assigned_slot),
            "Inicio cocina": hhmm(a.kitchen_start),
            "Estado": a.status,
            "Aviso": a.warning,
        })
    return pd.DataFrame(rows)


# -----------------------------
# Interfaz Streamlit
# -----------------------------

st.set_page_config(page_title="Control tiempos Temple Burger", layout="wide")

st.title("Control de tiempos · Temple Burger")

if "orders" not in st.session_state:
    st.session_state.orders = []

if "next_order_id" not in st.session_state:
    st.session_state.next_order_id = 1


with st.sidebar:
    st.header("Configuración")

    service_start_str = st.text_input("Inicio servicio", value="19:30")
    service_end_str = st.text_input("Fin servicio", value="23:00")
    slot_minutes = st.selectbox("Duración franja", [5, 10, 15], index=1)
    capacity_per_slot = st.number_input("Slots por franja", min_value=1, max_value=30, value=10)
    lead_time_minutes = st.number_input("Minutos antes para empezar cocina", min_value=1, max_value=30, value=10)

    st.caption("Cada burger ocupa 1 slot. El combo se marca con C, pero no ocupa slot extra.")


service_start = parse_hhmm(service_start_str)
service_end = parse_hhmm(service_end_str)
slots = generate_slots(service_start, service_end, int(slot_minutes))


st.subheader("Añadir pedido")

col1, col2, col3, col4 = st.columns([1.2, 1, 1, 2])

with col1:
    client = st.text_input("Cliente", value="Juan")

with col2:
    entry_time = st.text_input("Hora entrada", value=datetime.now().strftime("%H:%M"))

with col3:
    mode = st.selectbox("Tipo", ["FIFO", "HORA CONCRETA"])

with col4:
    requested_time = st.text_input("Hora concreta", value="21:00", disabled=(mode == "FIFO"))

items_text = st.text_input("Hamburguesas del pedido", value="1C, 2C", help="Ejemplo: 1C, 2C, 3. Cada elemento ocupa 1 slot. C = combo.")
notes = st.text_input("Notas", value="")

add_col, clear_col = st.columns([1, 1])

with add_col:
    if st.button("Añadir pedido", type="primary"):
        order = Order(
            order_id=st.session_state.next_order_id,
            client=client.strip() or f"Pedido {st.session_state.next_order_id}",
            entry_time=entry_time,
            mode=mode,
            requested_time=requested_time if mode == "HORA CONCRETA" else "",
            items_text=items_text,
            notes=notes,
        )
        st.session_state.orders.append(order)
        st.session_state.next_order_id += 1
        st.rerun()

with clear_col:
    if st.button("Vaciar pedidos"):
        st.session_state.orders = []
        st.session_state.next_order_id = 1
        st.rerun()


orders: List[Order] = st.session_state.orders

if not orders:
    st.info("Añade pedidos para empezar.")
    st.stop()


occupancy, allocations = allocate_orders(
    orders=orders,
    slots=slots,
    service_start=service_start,
    slot_minutes=int(slot_minutes),
    capacity_per_slot=int(capacity_per_slot),
    lead_time_minutes=int(lead_time_minutes),
)


st.subheader("Plan de franjas")

grid_df = build_slot_grid(occupancy, slots, int(capacity_per_slot))
st.dataframe(grid_df, use_container_width=True, hide_index=True)


st.subheader("Pedidos asignados")

alloc_df = build_allocations_table(allocations)
st.dataframe(alloc_df, use_container_width=True, hide_index=True)


st.subheader("Pedidos introducidos")

orders_df = pd.DataFrame([{
    "Pedido": o.order_id,
    "Cliente": o.client,
    "Entrada": o.entry_time,
    "Tipo": o.mode,
    "Hora pedida": o.requested_time,
    "Items": o.items_text,
    "Burgers": o.burger_count,
    "Combos": o.combo_count,
    "Notas": o.notes,
} for o in orders])

st.dataframe(orders_df, use_container_width=True, hide_index=True)


csv_plan = grid_df.to_csv(index=False).encode("utf-8-sig")
csv_orders = alloc_df.to_csv(index=False).encode("utf-8-sig")

col_export1, col_export2 = st.columns(2)

with col_export1:
    st.download_button(
        "Descargar plan de franjas CSV",
        data=csv_plan,
        file_name="plan_franjas_temple_burger.csv",
        mime="text/csv",
    )

with col_export2:
    st.download_button(
        "Descargar pedidos asignados CSV",
        data=csv_orders,
        file_name="pedidos_asignados_temple_burger.csv",
        mime="text/csv",
    )


st.markdown("---")
st.caption(
    "Regla operativa: no se parte un pedido entre franjas. Si no caben todas sus burgers en una franja, pasa a la siguiente con hueco suficiente."
)
