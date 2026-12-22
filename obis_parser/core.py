"""OBIS code parsing and measurement catalog for smart meters and energy gateways.

This module is dependency-free (standard library only) and provides:
- Object-oriented `OBIS` domain class with `OBIS.parse()`, canonicalization, and metadata.
- Full catalog of 39 German smart meter electricity registers (IEC 62056-6-1 / DIN 43863-3).
- Resolved measurement metadata via `obis.decode()` with 4-variant localization slugs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from enum import IntEnum, StrEnum
from string import hexdigits
from typing import Literal

from .dlms import DLMSUnit

_HEXDIGITS = set(hexdigits)
_OBIS_STRING_RE = re.compile(r"^(\d+)\s*-\s*(\d+)\s*:\s*(\d+)\s*\.\s*(\d+)\s*\.\s*(\d+)(?:\s*\*\s*(\d+))?$")
_OBIS_SHORT_STRING_RE = re.compile(r"^(\d+)\s*\.\s*(\d+)\s*\.\s*(\d+)(?:\s*\*\s*(\d+))?$")
_OBIS_DOT_HEX_RE = re.compile(
    r"^([0-9a-fA-F]{2})\.([0-9a-fA-F]{2})\.([0-9a-fA-F]{2})\."
    r"([0-9a-fA-F]{2})\.([0-9a-fA-F]{2})\.([0-9a-fA-F]{2})$"
)


class OBISMedium(IntEnum):
    """OBIS value group A medium codes (IEC 62056-6-1)."""

    ABSTRACT = 0
    ELECTRICITY = 1
    HEAT_COST_ALLOCATOR = 4
    COOLING = 5
    HEAT = 6
    GAS = 7
    COLD_WATER = 8
    HOT_WATER = 9
    OTHER = 15

    def __str__(self) -> str:
        """Return the medium's human-readable name."""
        return self.name.replace("_", " ").capitalize()

    @classmethod
    def from_code(cls, code: int) -> OBISMedium | None:
        """Resolve a raw group A code, or return None for reserved/unknown codes."""
        try:
            return cls(code)
        except ValueError:
            return None


#: Group B: Channel / sub-device index (0 = No channel / default)
type OBISChannel = int

#: Group C: Physical quantity (1 = Active power import, 2 = Active power export, etc.)
type OBISPhysicalQuantity = int

#: Group D: Measurement algorithm (8 = Energy register, 7 = Instantaneous power, etc.)
type OBISMeasurementType = int

#: Group E: Tariff rate register (0 = Total / unspecified, 1 = Tariff 1, etc.)
type OBISTariff = int

#: Group F: Billing period history (255 or 0 = Current period, 1..254 = Historic cycles)
type OBISBillingPeriod = int

type OBISDeviceClass = Literal[
    "current",
    "energy",
    "power",
    "voltage",
    "reactive_energy",
    "reactive_power",
    "apparent_power",
    "power_factor",
    "frequency",
    "signal_strength",
]

type OBISStateClass = Literal["measurement", "total_increasing"]

#: Value group A code for abstract objects (IEC 62056-6-1).
ABSTRACT_OBJECTS = 0

#: Medium code for electricity in the OBIS A field.
ELECTRICITY_MEDIUM = 1

#: F (billing period) values meaning "current period": absent, 0, or 255.
_CURRENT_PERIOD_F = (0, 255)

#: A measurement's identity: either the (C, D) OBIS value groups or an exact (C, D, E)
#: triplet for registers where E represents a specific phase/angle (e.g. phase angles 81.7.x).
type MeasurementKey = (
    tuple[OBISPhysicalQuantity, OBISMeasurementType] | tuple[OBISPhysicalQuantity, OBISMeasurementType, OBISTariff]
)


def _parse_obis_components(code: str) -> tuple[int, int, int, int, int, int | None] | None:
    """Parse a normalized OBIS string into its six components."""
    if match := _OBIS_STRING_RE.match(code):
        return (
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4)),
            int(match.group(5)),
            int(match.group(6)) if match.group(6) is not None else None,
        )

    if match := _OBIS_SHORT_STRING_RE.match(code):
        return (
            ELECTRICITY_MEDIUM,
            0,
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4)) if match.group(4) is not None else None,
        )

    if match := _OBIS_DOT_HEX_RE.match(code):
        return (
            int(match.group(1), 16),
            int(match.group(2), 16),
            int(match.group(3), 16),
            int(match.group(4), 16),
            int(match.group(5), 16),
            int(match.group(6), 16),
        )

    if len(code) == 12 and all(char in _HEXDIGITS for char in code):
        return (
            int(code[0:2], 16),
            int(code[2:4], 16),
            int(code[4:6], 16),
            int(code[6:8], 16),
            int(code[8:10], 16),
            int(code[10:12], 16),
        )

    return None


class UnitValidation(StrEnum):
    """Result of validating a reported DLMS unit against the catalog."""

    MATCH = "match"
    MISMATCH = "mismatch"
    MISSING = "missing"
    UNKNOWN = "unknown"
    NO_EXPECTATION = "no_expectation"


def _is_missing_dlms_unit(dlms_unit: float | str | DLMSUnit | None) -> bool:
    """Return whether a raw DLMS unit value expresses 'no unit'."""
    if dlms_unit is None:
        return True
    if isinstance(dlms_unit, bool):
        return False
    if isinstance(dlms_unit, str):
        stripped = dlms_unit.strip()
        if not stripped:
            return True
        try:
            return int(stripped, 10) == 0
        except ValueError:
            return False
    return dlms_unit == 0


@dataclass(frozen=True)
class OBIS:
    """A structured representation of an OBIS code (A-B:C.D.E*F)."""

    a: OBISMedium | int
    b: OBISChannel
    c: OBISPhysicalQuantity
    d: OBISMeasurementType
    e: OBISTariff
    f: OBISBillingPeriod | None = None

    def __post_init__(self) -> None:
        """Validate that the six OBIS groups fit into their byte range."""
        for name in ("a", "b", "c", "d", "e", "f"):
            value = getattr(self, name)
            if name == "f" and value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255:
                msg = f"OBIS component '{name}' must be an integer between 0 and 255"
                raise ValueError(msg)

    @classmethod
    def parse(cls, code: str) -> OBIS | None:
        """Parse an OBIS code from string, COSEM hex, dot-separated hex, or logical name."""
        if not isinstance(code, str):
            return None
        code = code.strip()
        if not code:
            return None

        # Handle COSEM logical names with meter suffixes (e.g. '0100010800ff.1test000000001.sm')
        if "." in code and len(code.split(".", 1)[0]) == 12:
            prefix = code.split(".", 1)[0]
            if all(char in _HEXDIGITS for char in prefix):
                code = prefix

        components = _parse_obis_components(code)
        if components is None:
            return None
        try:
            return cls(*components)
        except ValueError:
            return None

    @classmethod
    def from_string(cls, code: str) -> OBIS | None:
        """Alias for `OBIS.parse()`."""
        return cls.parse(code)

    def __str__(self) -> str:
        """Return the canonical OBIS string."""
        return self.to_obis_string()

    def to_obis_string(self) -> str:
        """Return the canonical OBIS string used for entity keys."""
        base = f"{int(self.a)}-{self.b}:{self.c}.{self.d}.{self.e}"
        if self.f is not None and self.f not in _CURRENT_PERIOD_F:
            base += f"*{self.f}"
        return base

    @property
    def canonical(self) -> str:
        """Canonical OBIS string representation."""
        return self.to_obis_string()

    @property
    def medium(self) -> OBISMedium | int:
        """Medium code (Group A), resolved to the enum when known."""
        resolved = OBISMedium.from_code(self.a)
        return self.a if resolved is None else resolved

    @property
    def channel(self) -> OBISChannel:
        """Channel / sub-device index (Group B)."""
        return self.b

    @property
    def physical_quantity(self) -> OBISPhysicalQuantity:
        """Physical quantity identifier (Group C)."""
        return self.c

    @property
    def measurement_type(self) -> OBISMeasurementType:
        """Measurement algorithm / processing type (Group D)."""
        return self.d

    @property
    def tariff(self) -> OBISTariff:
        """Tariff rate register (Group E)."""
        return self.e

    @property
    def billing_period(self) -> OBISBillingPeriod | None:
        """Billing period history index (Group F)."""
        return self.f

    @property
    def is_electricity(self) -> bool:
        """Return True if the code addresses the electricity medium (A=1)."""
        return self.a == ELECTRICITY_MEDIUM

    @property
    def is_abstract(self) -> bool:
        """Return True if the code addresses abstract objects (A=0)."""
        return self.a == ABSTRACT_OBJECTS

    @property
    def info(self) -> OBISMeasurementInfo | None:
        """Look up catalog metadata for this code's (C, D) measurement."""
        return _get_obis_info(self)

    @property
    def name(self) -> str:
        """English display name with channel/tariff qualifiers."""
        return self.describe().fallback_name

    @property
    def slug(self) -> str:
        """Localization slug with channel/tariff variant suffix."""
        return self.describe().slug

    @property
    def translation_key(self) -> str:
        """Alias for slug (Home Assistant translation compatibility)."""
        return self.slug

    @property
    def placeholders(self) -> dict[str, str]:
        """Channel and tariff placeholder mapping."""
        return self.describe().placeholders

    def describe(self) -> OBISNameDescriptor:
        """Resolve slug variant, placeholders, and English fallback name."""
        return _describe_obis(self, self.info)

    def decode(self) -> OBISMeasurement:
        """Decode into a fully-resolved OBISMeasurement object."""
        return _build_measurement(self, self.info)

    @property
    def dlms_unit(self) -> DLMSUnit | None:
        """Expected DLMS/COSEM physical unit code (IEC 62056-6-2) for this measurement."""
        info = self.info
        return info.dlms_unit if info is not None else None

    def validate_unit(self, dlms_unit: float | str | DLMSUnit | None) -> UnitValidation:
        """Classify a DLMS unit relative to the catalog expectation."""
        if _is_missing_dlms_unit(dlms_unit):
            return UnitValidation.MISSING
        supplied_unit = DLMSUnit.from_raw(dlms_unit)
        if supplied_unit is None:
            return UnitValidation.UNKNOWN
        expected_unit = self.dlms_unit
        if expected_unit is None:
            return UnitValidation.NO_EXPECTATION
        if supplied_unit == expected_unit:
            return UnitValidation.MATCH
        return UnitValidation.MISMATCH

    def scale_value(
        self,
        value: str | float | Decimal,
        scaler: int | str | None = 0,
        dlms_unit: float | str | DLMSUnit | None = None,
        *,
        validate_unit: bool = False,
    ) -> Decimal:
        """Scale a raw meter reading by ``10**scaler`` and convert Wh/VAh/varh to kWh/kVAh/kvarh.

        The physical unit is resolved in two steps:

        1. ``dlms_unit`` as reported by the gateway (DLMS code, numeric string or SI symbol,
           see :meth:`DLMSUnit.from_raw`).
        2. If that is missing or not a recognised ``DLMSUnit`` (e.g. ``None``, ``0``, ``""``,
           ``56``), the catalog unit of this OBIS code (:attr:`dlms_unit`) is used instead.

        Consequently, raw values of cataloged energy registers passed without a unit are
        assumed to be in Wh/VAh/varh and divided by 1000. Uncataloged codes without a
        recognised unit are only scaled by ``10**scaler``.

        The result is a :class:`~decimal.Decimal` so that all digits of the raw value
        are preserved.

        With ``validate_unit=True`` an unknown DLMS unit or one that contradicts
        the catalog expectation raises :class:`ValueError`. A missing unit is
        allowed and uses the catalog fallback.
        """
        numeric_value = Decimal(str(value))
        numeric_scaler = int(scaler) if scaler not in (None, "") else 0
        supplied_unit = DLMSUnit.from_raw(dlms_unit)
        if validate_unit:
            expected_unit = self.dlms_unit
            validation = self.validate_unit(dlms_unit)
            if validation is UnitValidation.UNKNOWN:
                msg = f"Unknown DLMS unit {dlms_unit!r} for OBIS {self.canonical}"
                raise ValueError(msg)
            if validation is UnitValidation.MISMATCH and supplied_unit is not None and expected_unit is not None:
                msg = (
                    f"DLMS unit {supplied_unit.name} does not match expected "
                    f"{expected_unit.name} for OBIS {self.canonical}"
                )
                raise ValueError(msg)
        resolved_unit = supplied_unit or self.dlms_unit
        exp = numeric_scaler - (3 if resolved_unit is not None and resolved_unit.is_kilo_energy else 0)
        with localcontext() as context:
            context.prec = max(context.prec, len(numeric_value.as_tuple().digits) + abs(exp) + 4)
            return numeric_value.scaleb(exp)


#: Backwards-compatibility alias for OBIS.
ParsedOBIS = OBIS


@dataclass(frozen=True)
class OBISMeasurementInfo:
    """Catalog metadata for a base (C, D) measurement."""

    name: str
    slug: str
    device_class: OBISDeviceClass | None
    state_class: OBISStateClass | None
    unit: str | None
    icon: str
    suggested_display_precision: int | None = None
    dlms_unit: DLMSUnit | None = None

    @property
    def translation_key(self) -> str:
        """Alias for slug (Home Assistant translation compatibility)."""
        return self.slug


@dataclass(frozen=True)
class OBISNameDescriptor:
    """Resolved naming descriptors for an OBIS code."""

    slug: str
    placeholders: dict[str, str] = field(default_factory=dict)
    fallback_name: str = ""

    @property
    def translation_key(self) -> str:
        """Alias for slug (Home Assistant translation compatibility)."""
        return self.slug


@dataclass(frozen=True)
class OBISMeasurement:
    """A fully-resolved OBIS measurement descriptor with units, device classes, and localized metadata."""

    code: OBIS
    canonical: str
    slug: str
    name: str
    unit: str | None
    device_class: OBISDeviceClass | None
    state_class: OBISStateClass | None
    icon: str
    suggested_display_precision: int | None
    placeholders: dict[str, str] = field(default_factory=dict)
    info: OBISMeasurementInfo | None = None

    @property
    def translation_key(self) -> str:
        """Alias for slug (Home Assistant translation compatibility)."""
        return self.slug

    @property
    def dlms_unit(self) -> DLMSUnit | None:
        """DLMS/COSEM physical unit code (IEC 62056-6-2) for this measurement."""
        return self.info.dlms_unit if self.info is not None else None


OBIS_CATALOG: dict[MeasurementKey, OBISMeasurementInfo] = {
    # Active energy (time-integral, D=8)
    (1, 8): OBISMeasurementInfo(
        "Active energy import",
        "active_energy_import",
        "energy",
        "total_increasing",
        "kWh",
        "mdi:home-import-outline",
        5,
        DLMSUnit.WATT_HOUR,
    ),
    (2, 8): OBISMeasurementInfo(
        "Active energy export",
        "active_energy_export",
        "energy",
        "total_increasing",
        "kWh",
        "mdi:home-export-outline",
        5,
        DLMSUnit.WATT_HOUR,
    ),
    # Reactive energy
    (3, 8): OBISMeasurementInfo(
        "Reactive energy import",
        "reactive_energy_import",
        "reactive_energy",
        "total_increasing",
        "kvarh",
        "mdi:home-import-outline",
        5,
        DLMSUnit.VAR_HOUR,
    ),
    (4, 8): OBISMeasurementInfo(
        "Reactive energy export",
        "reactive_energy_export",
        "reactive_energy",
        "total_increasing",
        "kvarh",
        "mdi:home-export-outline",
        5,
        DLMSUnit.VAR_HOUR,
    ),
    # Apparent energy (no standard HA device class / unit constant exists)
    (9, 8): OBISMeasurementInfo(
        "Apparent energy",
        "apparent_energy",
        None,
        "total_increasing",
        "kVAh",
        "mdi:flash",
        5,
        DLMSUnit.VOLT_AMPERE_HOUR,
    ),
    # Active power (instantaneous, D=7)
    (1, 7): OBISMeasurementInfo(
        "Active power import",
        "active_power_import",
        "power",
        "measurement",
        "W",
        "mdi:flash",
        1,
        DLMSUnit.WATT,
    ),
    (2, 7): OBISMeasurementInfo(
        "Active power export",
        "active_power_export",
        "power",
        "measurement",
        "W",
        "mdi:flash-outline",
        1,
        DLMSUnit.WATT,
    ),
    # Reactive power
    (3, 7): OBISMeasurementInfo(
        "Reactive power import",
        "reactive_power_import",
        "reactive_power",
        "measurement",
        "var",
        "mdi:flash",
        1,
        DLMSUnit.VAR,
    ),
    (4, 7): OBISMeasurementInfo(
        "Reactive power export",
        "reactive_power_export",
        "reactive_power",
        "measurement",
        "var",
        "mdi:flash-outline",
        1,
        DLMSUnit.VAR,
    ),
    # Apparent power
    (9, 7): OBISMeasurementInfo(
        "Apparent power",
        "apparent_power",
        "apparent_power",
        "measurement",
        "VA",
        "mdi:flash",
        1,
        DLMSUnit.VOLT_AMPERE,
    ),
    # Active power total + absolute
    (16, 7): OBISMeasurementInfo(
        "Active power total",
        "active_power_total",
        "power",
        "measurement",
        "W",
        "mdi:flash",
        1,
        DLMSUnit.WATT,
    ),
    (15, 7): OBISMeasurementInfo(
        "Absolute active power",
        "absolute_active_power",
        "power",
        "measurement",
        "W",
        "mdi:flash",
        1,
        DLMSUnit.WATT,
    ),
    # Active power per phase (signed vector sum)
    (36, 7): OBISMeasurementInfo(
        "Active power L1",
        "active_power_l1",
        "power",
        "measurement",
        "W",
        "mdi:flash",
        1,
        DLMSUnit.WATT,
    ),
    (56, 7): OBISMeasurementInfo(
        "Active power L2",
        "active_power_l2",
        "power",
        "measurement",
        "W",
        "mdi:flash",
        1,
        DLMSUnit.WATT,
    ),
    (76, 7): OBISMeasurementInfo(
        "Active power L3",
        "active_power_l3",
        "power",
        "measurement",
        "W",
        "mdi:flash",
        1,
        DLMSUnit.WATT,
    ),
    # Active power per phase, import (+P)
    (21, 7): OBISMeasurementInfo(
        "Active power import L1",
        "active_power_import_l1",
        "power",
        "measurement",
        "W",
        "mdi:flash",
        1,
        DLMSUnit.WATT,
    ),
    (41, 7): OBISMeasurementInfo(
        "Active power import L2",
        "active_power_import_l2",
        "power",
        "measurement",
        "W",
        "mdi:flash",
        1,
        DLMSUnit.WATT,
    ),
    (61, 7): OBISMeasurementInfo(
        "Active power import L3",
        "active_power_import_l3",
        "power",
        "measurement",
        "W",
        "mdi:flash",
        1,
        DLMSUnit.WATT,
    ),
    # Active power per phase, export (-P)
    (22, 7): OBISMeasurementInfo(
        "Active power export L1",
        "active_power_export_l1",
        "power",
        "measurement",
        "W",
        "mdi:flash-outline",
        1,
        DLMSUnit.WATT,
    ),
    (42, 7): OBISMeasurementInfo(
        "Active power export L2",
        "active_power_export_l2",
        "power",
        "measurement",
        "W",
        "mdi:flash-outline",
        1,
        DLMSUnit.WATT,
    ),
    (62, 7): OBISMeasurementInfo(
        "Active power export L3",
        "active_power_export_l3",
        "power",
        "measurement",
        "W",
        "mdi:flash-outline",
        1,
        DLMSUnit.WATT,
    ),
    # Voltage per phase + total
    (32, 7): OBISMeasurementInfo(
        "Voltage L1", "voltage_l1", "voltage", "measurement", "V", "mdi:sine-wave", 1, DLMSUnit.VOLT
    ),
    (52, 7): OBISMeasurementInfo(
        "Voltage L2", "voltage_l2", "voltage", "measurement", "V", "mdi:sine-wave", 1, DLMSUnit.VOLT
    ),
    (72, 7): OBISMeasurementInfo(
        "Voltage L3", "voltage_l3", "voltage", "measurement", "V", "mdi:sine-wave", 1, DLMSUnit.VOLT
    ),
    (12, 7): OBISMeasurementInfo(
        "Voltage", "voltage", "voltage", "measurement", "V", "mdi:sine-wave", 1, DLMSUnit.VOLT
    ),
    # Current per phase + total
    (31, 7): OBISMeasurementInfo(
        "Current L1", "current_l1", "current", "measurement", "A", "mdi:current-ac", 2, DLMSUnit.AMPERE
    ),
    (51, 7): OBISMeasurementInfo(
        "Current L2", "current_l2", "current", "measurement", "A", "mdi:current-ac", 2, DLMSUnit.AMPERE
    ),
    (71, 7): OBISMeasurementInfo(
        "Current L3", "current_l3", "current", "measurement", "A", "mdi:current-ac", 2, DLMSUnit.AMPERE
    ),
    (11, 7): OBISMeasurementInfo(
        "Current", "current", "current", "measurement", "A", "mdi:current-ac", 2, DLMSUnit.AMPERE
    ),
    # Power factor + frequency
    (13, 7): OBISMeasurementInfo(
        "Power factor",
        "power_factor",
        "power_factor",
        "measurement",
        None,
        "mdi:angle-acute",
        2,
        DLMSUnit.COUNT,
    ),
    (14, 7): OBISMeasurementInfo(
        "Frequency", "frequency", "frequency", "measurement", "Hz", "mdi:sine-wave", 2, DLMSUnit.HERTZ
    ),
    # Phase angles (C=81, D=7)
    (81, 7, 0): OBISMeasurementInfo(
        "Phase angle", "phase_angle", None, "measurement", "°", "mdi:angle-acute", 1, DLMSUnit.DEGREE
    ),
    (81, 7, 1): OBISMeasurementInfo(
        "Phase angle U(L2)-U(L1)",
        "phase_angle_u_l2_l1",
        None,
        "measurement",
        "°",
        "mdi:angle-acute",
        1,
        DLMSUnit.DEGREE,
    ),
    (81, 7, 2): OBISMeasurementInfo(
        "Phase angle U(L3)-U(L1)",
        "phase_angle_u_l3_l1",
        None,
        "measurement",
        "°",
        "mdi:angle-acute",
        1,
        DLMSUnit.DEGREE,
    ),
    (81, 7, 4): OBISMeasurementInfo(
        "Phase angle L1", "phase_angle_l1", None, "measurement", "°", "mdi:angle-acute", 1, DLMSUnit.DEGREE
    ),
    (81, 7, 15): OBISMeasurementInfo(
        "Phase angle L2", "phase_angle_l2", None, "measurement", "°", "mdi:angle-acute", 1, DLMSUnit.DEGREE
    ),
    (81, 7, 26): OBISMeasurementInfo(
        "Phase angle L3", "phase_angle_l3", None, "measurement", "°", "mdi:angle-acute", 1, DLMSUnit.DEGREE
    ),
    # Device metadata & identification (exact E=0)
    (0, 2, 0): OBISMeasurementInfo(
        "Firmware version",
        "firmware_version",
        None,
        None,
        None,
        "mdi:chip",
    ),
    (96, 1, 0): OBISMeasurementInfo(
        "Meter identification",
        "meter_identification",
        None,
        None,
        None,
        "mdi:identifier",
    ),
    # EMH CASA specific: Cellular Radio Signal
    (96, 99, 0): OBISMeasurementInfo(
        "RSSI",
        "rssi",
        "signal_strength",
        "measurement",
        "dBm",
        "mdi:signal",
        0,
        DLMSUnit.DBM,
    ),
}


def _get_obis_info(obis: OBIS) -> OBISMeasurementInfo | None:
    """Look up measurement metadata from the catalog by (C, D, E) or (C, D)."""
    if not (obis.is_electricity or obis.is_abstract):
        return None

    if obis.f is not None and obis.f not in _CURRENT_PERIOD_F:
        return None

    if info := OBIS_CATALOG.get((obis.c, obis.d, obis.e)):
        return info

    return OBIS_CATALOG.get((obis.c, obis.d))


def _has_tariff(e: int) -> bool:
    """A tariff register is any E in 1..254; 0 and 255 mean total/unspecified."""
    return 1 <= e < 255


def _describe_obis(obis: OBIS, info: OBISMeasurementInfo | None) -> OBISNameDescriptor:
    """Resolve slug variant, placeholders, and fallback name for an OBIS code."""
    if info is None:
        canonical = obis.to_obis_string()
        return OBISNameDescriptor(
            slug="unknown_code",
            placeholders={"code": canonical},
            fallback_name=f"OBIS {canonical}",
        )

    has_channel = obis.b != 0
    is_exact_e = (obis.c, obis.d, obis.e) in OBIS_CATALOG
    has_tariff = not is_exact_e and _has_tariff(obis.e)

    placeholders: dict[str, str] = {}
    fallback = info.name
    if has_channel and has_tariff:
        suffix = "_channel_tariff"
        placeholders = {"channel": str(obis.b), "tariff": str(obis.e)}
        fallback = f"{info.name} (Channel {obis.b}, Tariff {obis.e})"
    elif has_channel:
        suffix = "_channel"
        placeholders = {"channel": str(obis.b)}
        fallback = f"{info.name} (Channel {obis.b})"
    elif has_tariff:
        suffix = "_tariff"
        placeholders = {"tariff": str(obis.e)}
        fallback = f"{info.name} (Tariff {obis.e})"
    else:
        suffix = ""

    return OBISNameDescriptor(
        slug=f"{info.slug}{suffix}",
        placeholders=placeholders,
        fallback_name=fallback,
    )


def _build_measurement(obis: OBIS, info: OBISMeasurementInfo | None) -> OBISMeasurement:
    """Assemble a complete OBISMeasurement object from parsed code and catalog info."""
    descriptor = _describe_obis(obis, info)
    canonical = obis.to_obis_string()

    if info is None:
        return OBISMeasurement(
            code=obis,
            canonical=canonical,
            slug=descriptor.slug,
            name=descriptor.fallback_name,
            unit=None,
            device_class=None,
            state_class=None,
            icon="mdi:gauge",
            suggested_display_precision=None,
            placeholders=descriptor.placeholders,
            info=None,
        )

    return OBISMeasurement(
        code=obis,
        canonical=canonical,
        slug=descriptor.slug,
        name=descriptor.fallback_name,
        unit=info.unit,
        device_class=info.device_class,
        state_class=info.state_class,
        icon=info.icon,
        suggested_display_precision=info.suggested_display_precision,
        placeholders=descriptor.placeholders,
        info=info,
    )
