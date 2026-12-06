# Tyre Route Optimizer

Plan tyre collection routes with vehicle capacity and daily time limits. Includes Excel input, OR-Tools routing, Google Maps driving times, and a browser interface that shows every day's route on a map.

![Planning eight pickups: choose the workbook, enter the depot, plan, then follow each day's route on Google Maps and in its timed stop list](docs/planner.gif)

## Run

Python 3.11:

```sh
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e .
tyre-route-optimizer
```

The planner starts on your computer and opens in the browser at `http://localhost:8765` (use `--port` to change it, `--no-browser` to open it yourself). It only accepts connections from this computer. Stop it with Ctrl+C.

In the planner, drop in an Excel workbook, enter the depot and press **Plan routes**. Each day gets its own colour on the map, a timed stop list, and Google Maps links for the driver. **Download an example** gives a ready-to-plan workbook. **Try the offline demo** shows the interface with fictional garages and synthetic travel times, without an API key.

For live planning, set `GOOGLE_MAPS_API_KEY` in your environment or in a `.env` file in the folder you start the planner from. The key's Google Cloud project needs billing and these APIs:

| API | Used for |
| --- | --- |
| Geocoding API | Turning pickup addresses into coordinates |
| Routes API | Driving-time matrix and road shapes, without live traffic |
| Maps JavaScript API | The interactive map in the browser (optional) |

Without the Maps JavaScript API, the planner draws the same routes on a schematic map, and the Google Maps links still work. Optional: `GOOGLE_MAPS_BROWSER_KEY` uses a separate key for the browser map, and `GOOGLE_MAPS_MAP_ID` a custom map style.

The offline JSON example needs no key: `tyre-route-optimizer --demo`.

Excel headers: `Recipient_Name`, `Address_Line1`, `Postal_Code`, `ServiceTime`, `Quantity`. Service time is minutes; tyre quantities must be positive whole numbers. Addresses use Swiss postcodes.

Each route starts and ends at the depot, carries at most 95 tyres, and includes driving, service and per-stop buffer time. Every result is independently checked. The solver searches for a feasible low-travel-time plan; it does not prove global optimality.

## Test

```sh
python -m unittest discover -s tests -v
```
