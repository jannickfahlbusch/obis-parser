"""DLMS/COSEM physical unit enumeration and resolution (IEC 62056-6-2)."""

from __future__ import annotations

from enum import IntEnum


class DLMSUnit(IntEnum):
    """DLMS/COSEM physical unit enumeration (IEC 62056-6-2)."""

    DEGREE = 8
    JOULE = 25
    JOULE_PER_HOUR = 26
    WATT = 27
    VOLT_AMPERE = 28
    VAR = 29
    WATT_HOUR = 30
    VOLT_AMPERE_HOUR = 31
    VAR_HOUR = 32
    AMPERE = 33
    COULOMB = 34
    VOLT = 35
    HERTZ = 44
    DBM = 70
    COUNT = 255

    @property
    def is_kilo_energy(self) -> bool:
        """Return True if this unit is an energy unit scaled to kilo-units (kWh/kVAh/kvarh) in the catalog."""
        return self in _KILO_ENERGY_UNITS

    @classmethod
    def from_raw(cls, value: float | str | DLMSUnit | None) -> DLMSUnit | None:
        """Resolve a raw DLMS unit code (int, integral float or string) or SI symbol into a ``DLMSUnit``.

        Returns ``None`` for missing, boolean, non-integral (e.g. ``30.7``) or unknown codes.
        """
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, str):
            cleaned = value.strip()
            if symbol_unit := _SYMBOL_TO_DLMS_UNIT.get(cleaned):
                return symbol_unit
            raw_code: int | str = cleaned
        elif isinstance(value, float):
            if not value.is_integer():
                return None
            raw_code = int(value)
        else:
            raw_code = value
        try:
            return cls(int(raw_code))
        except ValueError:
            return None


_SYMBOL_TO_DLMS_UNIT: dict[str, DLMSUnit] = {
    "°": DLMSUnit.DEGREE,
    "J": DLMSUnit.JOULE,
    "J/h": DLMSUnit.JOULE_PER_HOUR,
    "W": DLMSUnit.WATT,
    "VA": DLMSUnit.VOLT_AMPERE,
    "var": DLMSUnit.VAR,
    "Wh": DLMSUnit.WATT_HOUR,
    "VAh": DLMSUnit.VOLT_AMPERE_HOUR,
    "varh": DLMSUnit.VAR_HOUR,
    "A": DLMSUnit.AMPERE,
    "C": DLMSUnit.COULOMB,
    "V": DLMSUnit.VOLT,
    "Hz": DLMSUnit.HERTZ,
    "dBm": DLMSUnit.DBM,
}

_KILO_ENERGY_UNITS: frozenset[DLMSUnit] = frozenset(
    {
        DLMSUnit.WATT_HOUR,
        DLMSUnit.VOLT_AMPERE_HOUR,
        DLMSUnit.VAR_HOUR,
    }
)
