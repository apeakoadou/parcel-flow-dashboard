# Parcel Flow Delay Dashboard (Power BI + Python)

An end-to-end analytics prototype that shows **where and when parcels risk missing their truck** in a parcel sorting centre, and whether staffing matches the arrival waves.

> **All data is simulated.** No real company, customer or operational data is used. The numbers in this project illustrate the method and are not findings about any real site.

![Dashboard](docs/dashboard.png)

## The business problem

Parcels arrive in waves throughout the day, but outbound trucks leave at fixed times. When backlog is high close to a truck's loading deadline, parcels miss that departure and are delayed. Some destinations are prioritised, which can shift delays onto other regions.

The dashboard answers:

- At which hours does backlog build up?
- Which regions see the most parcels delayed by at least one truck?
- How much time does a delayed parcel lose on average?
- How do these patterns change by weekday and on peak days?

## What is in this repository

| Path | Purpose |
|---|---|
| `src/generate_parcel_data.py` | Python simulator that creates the synthetic dataset (9 CSV tables) |
| `powerbi/parcelflow.pbix` | Power BI report: data model, DAX measures and dashboard |
| `docs/` | Screenshots and the data model diagram |
| `requirements.txt` | Python dependencies |

## How the simulation works

- 10 regions (5 priority, 5 other) and 40 stations, simulated over 6 weeks with peak days.
- Parcels arrive in three waves per day. Operators sort them every 15 minutes, and unsorted parcels form a backlog.
- Sorted parcels fill containers of 60. A container closes when full, at a truck loading deadline, or at the end of a shift.
- Each container is assigned to the earliest truck of its region that it can still catch. A batch of parcels is "delayed" if it ends up on a later truck than the one it could have made with normal sorting time.

Key assumptions (editable at the top of the script): staffing per team, shift hours, truck departure times, sorting rate per operator, and a 10% capacity boost for priority regions. Because of that boost, the priority-versus-other gap is partly built into the simulation.

## Data model

```mermaid
erDiagram
  dim_region ||--o{ dim_station : has
  dim_region ||--o{ fact_hourly_flow : receives
  dim_region ||--o{ fact_shift_end_backlog : hands_over
  dim_station ||--o{ fact_container : fills
  dim_station ||--o{ fact_station_hourly : scans
  dim_truck ||--o{ fact_container : carries
  fact_container ||--o{ fact_parcel_batch : contains
  dim_date ||--o{ fact_hourly_flow : on_date
  dim_date ||--o{ fact_container : on_date
```

A star schema with dimension tables for region, station, truck and date, and fact tables for hourly flow, containers, parcel batches, station scans and shift-end backlog.

## Main DAX measures

- `Total Parcels`, `Delayed Parcels`, `% Delayed`
- `% Delayed Priority`, `% Delayed Other`
- `Parcel Hours Lost`, `Avg Hours Lost per Delayed Parcel`
- `Avg Backlog` (average unsorted parcels per hour of day)

## Run it yourself

```bash
pip install -r requirements.txt
python src/generate_parcel_data.py
```

This creates a `synthetic_parcel_data/` folder with the CSV files. In Power BI Desktop, open `powerbi/parcelflow.pbix` and point its data sources to your generated folder (Home → Transform data → Data source settings).

## Ideas for next steps

- A truck-risk page showing upcoming departures, buffer time and a red/amber/green flag.
- Station load balance across all stations and a shift handover view.
- Replace the simulated tables with aggregated exports from a real system, with the appropriate approvals.

## Author

Kwaku Adou, Master's in Data Analytics (University of Fribourg).
