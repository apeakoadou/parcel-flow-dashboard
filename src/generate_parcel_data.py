"""
Synthetic parcel-center data generator for a Power BI prototype.

ALL DATA IS SIMULATED. No real company data is used.

Model in short:
- Parcels arrive per region in waves through the day (15-minute steps).
- Stations/operators sort them (capacity per step). What cannot be sorted waits (backlog).
- Sorted parcels fill containers (60 parcels). A container closes when:
    full / a truck loading deadline is reached / a shift ends (last partial container).
- Each container is assigned to the earliest truck of its region whose loading
  deadline (departure minus buffer) is still ahead.
- A parcel batch is "delayed" if it ended up on a later truck than the one it
  could have made if it had been sorted within MIN_PROCESS_MIN after arrival.

Requires: pandas, numpy.   Run: python generate_parcel_data.py
"""
import bisect
import os
from collections import deque
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

# ----------------------------- SETTINGS (edit me) -----------------------------
SEED = 42
START_DATE = date(2026, 11, 2)
N_DAYS = 42                      # simulated days (a flush day is added at the end)
STEP_MIN = 15                    # simulation step in minutes
OUT_DIR = "synthetic_parcel_data"

CONTAINER_CAP = 60               # parcels per container
LOAD_BUFFER_MIN = 30             # containers must close this long before departure
MIN_PROCESS_MIN = 60             # normal time needed from arrival to closed container
RATE_PER_OP_HOUR = 90            # parcels one operator scans per hour
OPS_PER_STATION = 2
TARGET_UTILISATION = 0.75        # average load vs. capacity (higher = more backlog)
PRIORITY_BOOST = 1.10            # priority regions get 10% more effective capacity
TEAM_FACTOR = {"Morning": 1.0, "Evening": 0.85}   # relative staffing per team
HANDOVER_DIP = 0.80              # capacity in the first 30 min after a shift change
SHIFT_CHANGE_HOURS = (6, 18)     # Morning 06-18, Evening 18-06 (adjust to your site)

# id, name, language area, priority (Swiss German first), number of stations
REGIONS = [
    ("ZH", "Zurich", "German", True, 5),
    ("BE", "Bern", "German", True, 5),
    ("BS", "Basel", "German", True, 5),
    ("LU", "Central Switzerland", "German", True, 5),
    ("SG", "Eastern Switzerland", "German", True, 5),
    ("GE", "Geneva", "French", False, 3),
    ("VD", "Vaud", "French", False, 3),
    ("VS", "Valais", "French", False, 3),
    ("FR", "Fribourg", "French", False, 3),
    ("TI", "Ticino", "Italian", False, 3),
]
PRIORITY_DEPARTURES = ["03:00", "08:00", "14:00", "20:00"]
OTHER_DEPARTURES = ["04:30", "11:00", "19:00"]

WEEKDAY_FACTOR = [1.15, 1.05, 1.00, 1.00, 1.10, 0.70, 0.40]   # Mon..Sun
SPECIAL_DAYS = {date(2026, 11, 27): 1.35, date(2026, 11, 30): 1.25}  # peak days
# ------------------------------------------------------------------------------

rng = np.random.default_rng(SEED)
STEP = timedelta(minutes=STEP_MIN)


def arrival_curve():
    """Relative arrival intensity per hour: three inbound waves (~05h, 14h, 22h)."""
    h = np.arange(24)
    c = np.full(24, 0.35)
    for peak, width, weight in [(5, 2.0, 1.0), (14, 2.5, 0.7), (22, 2.5, 1.1)]:
        d = np.minimum(np.abs(h - peak), 24 - np.abs(h - peak))
        c += weight * np.exp(-0.5 * (d / width) ** 2)
    return c / c.mean()


CURVE = arrival_curve()


def day_factor(d):
    return WEEKDAY_FACTOR[d.weekday()] * SPECIAL_DAYS.get(d, 1.0)


def team_at(ts):
    return "Morning" if SHIFT_CHANGE_HOURS[0] <= ts.hour < SHIFT_CHANGE_HOURS[1] else "Evening"


def shift_key(ts):
    d = ts.date()
    if ts.hour < SHIFT_CHANGE_HOURS[0]:
        d -= timedelta(days=1)
    return d, team_at(ts)


def take(dq, n):
    """Remove n parcels from the front of a queue of [timestamp, count] cohorts."""
    out = []
    while n > 0 and dq:
        ts0, k = dq[0]
        if k <= n:
            out.append((ts0, k))
            n -= k
            dq.popleft()
        else:
            out.append((ts0, n))
            dq[0][1] = k - n
            n = 0
    return out


# ------------------------------ dimension tables ------------------------------
start_dt = datetime.combine(START_DATE, time(0, 0))
arrivals_end = start_dt + timedelta(days=N_DAYS)
sim_end = arrivals_end + timedelta(days=1)          # flush day: no new arrivals

dim_region, dim_station, truck_rows = [], [], []
deps, deadlines, station_ids, station_w = {}, {}, {}, {}

for rid, name, area, prio, n_st in REGIONS:
    dim_region.append(dict(region_id=rid, region_name=name, language_area=area,
                           is_priority=prio, n_stations=n_st))
    ids = [f"{rid}-{i + 1:02d}" for i in range(n_st)]
    station_ids[rid] = ids
    station_w[rid] = rng.dirichlet(np.ones(n_st) * 3)      # uneven station load
    dim_station += [dict(station_id=s, region_id=rid) for s in ids]

    offset = int(rng.integers(-4, 5)) * 15                  # region-specific shift in minutes
    pattern = PRIORITY_DEPARTURES if prio else OTHER_DEPARTURES
    all_deps = []
    for day_off in range(-1, N_DAYS + 4):
        d = START_DATE + timedelta(days=day_off)
        day_deps = [datetime.combine(d, time(int(p[:2]), int(p[3:]))) + timedelta(minutes=offset)
                    for p in pattern]
        last = max(day_deps)
        for dep in day_deps:
            all_deps.append(dep)
            truck_rows.append(dict(
                truck_id=f"T-{rid}-{dep:%Y%m%d-%H%M}", region_id=rid, departure_ts=dep,
                departure_date=dep.date(), is_first_of_day=dep == min(day_deps),
                is_last_of_day=dep == last))
    all_deps.sort()
    deps[rid] = all_deps
    deadlines[rid] = [d - timedelta(minutes=LOAD_BUFFER_MIN) for d in all_deps]

dim_truck = pd.DataFrame(truck_rows)
region_info = {r[0]: r for r in REGIONS}

# ------------------------------ simulation ------------------------------------
steps, containers, batches, shift_end_rows = [], [], [], []
attendance = {}
container_counter = 0

for rid, name, area, prio, n_st in REGIONS:
    base_rate = n_st * OPS_PER_STATION * RATE_PER_OP_HOUR * TARGET_UTILISATION  # parcels/h
    queue, open_c = deque(), deque()
    queue_n = open_n = 0
    dl_set = set(deadlines[rid])

    def emit(cohorts, close_ts, reason):
        global container_counter
        container_counter += 1
        cid = f"C{container_counter:06d}"
        n = sum(k for _, k in cohorts)
        dep_i = bisect.bisect_left(deadlines[rid], close_ts)
        dep = deps[rid][dep_i]
        truck_id = f"T-{rid}-{dep:%Y%m%d-%H%M}"
        st = rng.choice(station_ids[rid], p=station_w[rid])
        containers.append(dict(
            container_id=cid, region_id=rid, station_id=st, closing_ts=close_ts,
            parcels=n, capacity=CONTAINER_CAP, fill_rate=round(n / CONTAINER_CAP, 3),
            close_reason=reason, truck_id=truck_id, departure_ts=dep,
            buffer_min=(deadlines[rid][dep_i] - close_ts).total_seconds() / 60))
        for arr_ts, k in cohorts:
            p_i = bisect.bisect_left(deadlines[rid], arr_ts + timedelta(minutes=MIN_PROCESS_MIN))
            planned = deps[rid][p_i]
            batches.append(dict(
                container_id=cid, region_id=rid, arrival_ts=arr_ts, parcels=k,
                planned_truck_id=f"T-{rid}-{planned:%Y%m%d-%H%M}", actual_truck_id=truck_id,
                trucks_missed=max(0, dep_i - p_i),
                delay_hours=round(max(0.0, (dep - planned).total_seconds() / 3600), 2)))

    ts = start_dt
    while ts < sim_end:
        close_ts = ts + STEP
        team = team_at(ts)
        # arrivals
        arr = 0
        if ts < arrivals_end:
            lam = base_rate * CURVE[ts.hour] * day_factor(ts.date()) * STEP_MIN / 60
            arr = int(rng.poisson(lam))
            if arr:
                queue.append([ts, arr])
                queue_n += arr
        # capacity
        key = shift_key(ts)
        if (rid, key) not in attendance:
            attendance[(rid, key)] = 1 - rng.uniform(0.0, 0.15)      # daily absence
        ops = n_st * OPS_PER_STATION * TEAM_FACTOR[team] * attendance[(rid, key)]
        since_change = ((ts.hour - SHIFT_CHANGE_HOURS[0]) % 12) * 60 + ts.minute
        dip = HANDOVER_DIP if since_change < 30 else 1.0
        cap = ops * RATE_PER_OP_HOUR * STEP_MIN / 60 * dip * (PRIORITY_BOOST if prio else 1.0)
        cap = int(cap * rng.normal(1.0, 0.05))
        # sorting
        done = take(queue, min(cap, queue_n))
        done_n = sum(k for _, k in done)
        queue_n -= done_n
        for c in done:
            open_c.append([c[0], c[1]])
        open_n += done_n
        steps.append(dict(region_id=rid, ts=ts, arrivals=arr, processed=done_n,
                          backlog=queue_n, operators=round(ops, 1), capacity=cap))
        # container closing rules
        while open_n >= CONTAINER_CAP:
            emit(take(open_c, CONTAINER_CAP), close_ts, "full")
            open_n -= CONTAINER_CAP
        if close_ts in dl_set and open_n > 0:
            emit(take(open_c, open_n), close_ts, "truck_deadline")
            open_n = 0
        if close_ts.hour in SHIFT_CHANGE_HOURS and close_ts.minute == 0:
            shift_end_rows.append(dict(region_id=rid, shift_end_ts=close_ts, team_ending=team,
                                       leftover_parcels=queue_n))
            if open_n > 0:
                emit(take(open_c, open_n), close_ts, "shift_end")
                open_n = 0
        ts = close_ts

# ------------------------------ fact tables -----------------------------------
st_df = pd.DataFrame(steps)
st_df["hour_ts"] = st_df["ts"].dt.floor("h")
fact_hourly = (st_df.groupby(["region_id", "hour_ts"])
               .agg(arrivals=("arrivals", "sum"), processed=("processed", "sum"),
                    backlog_end=("backlog", "last"), operators=("operators", "mean"),
                    capacity=("capacity", "sum")).reset_index())
fact_hourly["team"] = fact_hourly["hour_ts"].apply(team_at)
fact_hourly["operators"] = fact_hourly["operators"].round(1)

rows = []
for r in fact_hourly.itertuples():
    split = rng.multinomial(int(r.processed), station_w[r.region_id])
    rows += [dict(station_id=s, region_id=r.region_id, hour_ts=r.hour_ts, parcels_scanned=int(n))
             for s, n in zip(station_ids[r.region_id], split)]
fact_station = pd.DataFrame(rows)

dates = pd.date_range(START_DATE, periods=N_DAYS + 1)
dim_date = pd.DataFrame(dict(
    date=dates, year=dates.year, month=dates.month, week=dates.isocalendar().week.values,
    weekday=dates.day_name(), is_peak_day=[d.date() in SPECIAL_DAYS for d in dates]))

fact_container = pd.DataFrame(containers)
fact_batch = pd.DataFrame(batches)
fact_shift_end = pd.DataFrame(shift_end_rows)

os.makedirs(OUT_DIR, exist_ok=True)
for name, df in dict(
        dim_region=pd.DataFrame(dim_region), dim_station=pd.DataFrame(dim_station),
        dim_truck=dim_truck, dim_date=dim_date, fact_hourly_flow=fact_hourly,
        fact_container=fact_container, fact_parcel_batch=fact_batch,
        fact_shift_end_backlog=fact_shift_end, fact_station_hourly=fact_station).items():
    df.to_csv(os.path.join(OUT_DIR, f"{name}.csv"), index=False)
    print(f"{name:26s} {len(df):>8,d} rows")

# ------------------------------ quick sanity summary --------------------------
b = fact_batch.merge(pd.DataFrame(dim_region)[["region_id", "is_priority"]], on="region_id")
b["delayed_parcels"] = b["parcels"].where(b["trucks_missed"] > 0, 0)
share = b.groupby("is_priority")[["delayed_parcels", "parcels"]].sum()
print("\nShare of parcels delayed by at least one truck (%):")
print((share["delayed_parcels"] / share["parcels"] * 100).round(1).to_string())
print("\nAverage container fill rate:", round(fact_container["fill_rate"].mean(), 2))
print("Average leftover at shift end:", round(fact_shift_end["leftover_parcels"].mean(), 1))
