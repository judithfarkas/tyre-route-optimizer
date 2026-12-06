"""Excel input schema and conversion to validated pickup records."""

import re

import pandas as pd

from .domain import CAPACITY, _decimal, _integer, minutes_to_seconds
from .models import PickupData

DEPOT_NAME = "Collection Depot"
DEPOT_ADDRESS = "Synthetic depot (configure an address for live planning)"
REQUIRED_COLUMNS = ("Recipient_Name", "Address_Line1", "Postal_Code", "ServiceTime", "Quantity")


def validate_input_frame(info: pd.DataFrame) -> pd.DataFrame:
    """Validate customer rows before any paid Maps requests are made."""
    info = info.copy()
    info.columns = [str(column).strip() for column in info.columns]
    if info.columns.duplicated().any():
        raise ValueError("The spreadsheet contains duplicate column headers.")
    missing = [column for column in REQUIRED_COLUMNS if column not in info.columns]
    if missing:
        raise ValueError("Missing spreadsheet columns: " + ", ".join(missing) + ".")
    if info.empty:
        raise ValueError("The spreadsheet has no pickup rows.")
    info = info.reset_index(drop=True)
    for column in ("Recipient_Name", "Address_Line1", "Postal_Code"):
        info[column] = info[column].astype(object)
    for index in range(len(info)):
        row = index + 2  # Excel's first row contains headers.
        for column in ("Recipient_Name", "Address_Line1", "Postal_Code"):
            value = info.at[index, column]
            if pd.isna(value) or not str(value).strip():
                raise ValueError(f"Excel row {row}: {column} is required.")
        for column in ("Recipient_Name", "Address_Line1"):
            info.at[index, column] = str(info.at[index, column]).strip()
        postal = str(info.at[index, "Postal_Code"]).strip()
        if re.fullmatch(r"\d{4}\.0+", postal):
            postal = postal.split(".")[0]
        if not re.fullmatch(r"\d{4}", postal):
            raise ValueError(f"Excel row {row}: Postal_Code must be a four-digit Swiss postcode.")
        # Convert numeric columns below as complete lists to avoid pandas coercion.
        info.at[index, "Postal_Code"] = postal
    quantities = []
    service_minutes = []
    for index, record in info.iterrows():
        row = index + 2
        quantity = _integer(record["Quantity"], f"Excel row {row}: Quantity", minimum=1)
        if quantity > CAPACITY:
            raise ValueError(
                f"Excel row {row}: {quantity} tyres exceed the {CAPACITY}-tyre capacity. "
                "A pickup cannot be split across routes."
            )
        minutes_to_seconds(record["ServiceTime"], f"Excel row {row}: ServiceTime")
        quantities.append(quantity)
        service_minutes.append(_decimal(record["ServiceTime"], f"Excel row {row}: ServiceTime"))
    info["Quantity"] = quantities
    info["ServiceTime"] = service_minutes
    info["Postal_Code"] = [str(value) for value in info["Postal_Code"]]
    return info


def load_pickups(
    path, *, depot_name: str = DEPOT_NAME, depot_address: str = DEPOT_ADDRESS
) -> PickupData:
    try:
        info = pd.read_excel(path, dtype={"Postal_Code": str})
    except Exception:
        raise ValueError(
            "Could not read the Excel file. Select a valid, readable .xlsx workbook."
        ) from None
    info = validate_input_frame(info)
    addresses = [depot_address] + [
        f"{record.Address_Line1}, {record.Postal_Code}, Switzerland" for record in info.itertuples()
    ]
    return {
        "names": [depot_name] + info["Recipient_Name"].tolist(),
        "addresses": addresses,
        "service_seconds": [0] + [minutes_to_seconds(value) for value in info["ServiceTime"]],
        "quantities": [0] + [int(value) for value in info["Quantity"]],
    }
