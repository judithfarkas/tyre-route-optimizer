# Tyre Route Optimizer

Plan tyre collection routes with vehicle capacity and daily time limits. Includes Excel input, OR-Tools routing, Google Maps driving times, and a desktop interface.

## Run

Python 3.11:

```sh
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e '.[gui]'
python -m tyre_route_optimizer --demo
python -m tyre_route_optimizer
```

The offline demo uses fictional garages and synthetic travel times; no API key is needed. For live planning, set `GOOGLE_MAPS_API_KEY` in your environment or `.env` and enter a depot address in the interface. The key's Google Cloud project needs billing, the Geocoding API for addresses and the Routes API for driving times.

Excel headers: `Recipient_Name`, `Address_Line1`, `Postal_Code`, `ServiceTime`, `Quantity`. Service time is minutes; tyre quantities must be positive whole numbers. Addresses use Swiss postcodes.

Each route starts and ends at the depot, carries at most 95 tyres, and includes driving, service and per-stop buffer time. Every result is independently checked. The solver searches for a feasible low-travel-time plan; it does not prove global optimality.

## Test

```sh
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
```
