"""Tests for OBIS.decode() and OBIS naming methods."""

from decimal import Decimal

import pytest

from obis_parser import (
    OBIS,
    DLMSUnit,
    OBISMeasurement,
    OBISNameDescriptor,
    UnitValidation,
)


class TestOBISNaming:
    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            # 1. Base register without modifiers
            (
                "1-0:1.8.0",
                OBISNameDescriptor(
                    slug="active_energy_import",
                    placeholders={},
                    fallback_name="Active energy import",
                ),
            ),
            # 2. Channel qualifier on base register
            (
                "1-1:1.8.0",
                OBISNameDescriptor(
                    slug="active_energy_import_channel",
                    placeholders={"channel": "1"},
                    fallback_name="Active energy import (Channel 1)",
                ),
            ),
            # 3. Tariff qualifier on base register
            (
                "1-0:1.8.2",
                OBISNameDescriptor(
                    slug="active_energy_import_tariff",
                    placeholders={"tariff": "2"},
                    fallback_name="Active energy import (Tariff 2)",
                ),
            ),
            # 4. Channel + tariff on base register
            (
                "1-3:1.8.4",
                OBISNameDescriptor(
                    slug="active_energy_import_channel_tariff",
                    placeholders={"channel": "3", "tariff": "4"},
                    fallback_name="Active energy import (Channel 3, Tariff 4)",
                ),
            ),
            # 5. Tariff total / unspecified (E=255) generates no tariff suffix
            (
                "1-0:1.8.255",
                OBISNameDescriptor(
                    slug="active_energy_import",
                    placeholders={},
                    fallback_name="Active energy import",
                ),
            ),
            # 6. Exact (C, D, E) register ignores tariff E (no _tariff suffix despite E=4)
            (
                "1-0:81.7.4",
                OBISNameDescriptor(
                    slug="phase_angle_l1",
                    placeholders={},
                    fallback_name="Phase angle L1",
                ),
            ),
            # 7. Channel on exact (C, D, E) register generates _channel, NOT _channel_tariff
            (
                "1-1:81.7.4",
                OBISNameDescriptor(
                    slug="phase_angle_l1_channel",
                    placeholders={"channel": "1"},
                    fallback_name="Phase angle L1 (Channel 1)",
                ),
            ),
        ],
    )
    def test_describe_qualifier_patterns(
        self,
        code: str,
        expected: OBISNameDescriptor,
    ) -> None:
        """Verify naming, slug variants, and placeholders across all qualifier patterns."""
        obis = OBIS.parse(code)
        assert obis is not None
        assert obis.describe() == expected

    def test_naming_convenience_properties(self) -> None:
        """Verify OBIS properties forward to OBISNameDescriptor fields."""
        obis = OBIS.parse("1-1:1.8.2")
        assert obis is not None
        desc = obis.describe()
        assert obis.name == desc.fallback_name == "Active energy import (Channel 1, Tariff 2)"
        assert obis.slug == desc.slug == "active_energy_import_channel_tariff"
        assert obis.translation_key == desc.translation_key == "active_energy_import_channel_tariff"
        assert obis.placeholders == desc.placeholders == {"channel": "1", "tariff": "2"}


class TestOBISDecode:
    def test_decode_direct_dataclass_comparison(self) -> None:
        """Verify fully-resolved OBISMeasurement dataclass construction directly."""
        obis_energy = OBIS(1, 0, 1, 8, 0)
        assert obis_energy.decode() == OBISMeasurement(
            code=obis_energy,
            canonical="1-0:1.8.0",
            slug="active_energy_import",
            name="Active energy import",
            unit="kWh",
            device_class="energy",
            state_class="total_increasing",
            icon="mdi:home-import-outline",
            suggested_display_precision=5,
            placeholders={},
            info=obis_energy.info,
        )

        obis_angle = OBIS(1, 0, 81, 7, 4)
        assert obis_angle.decode() == OBISMeasurement(
            code=obis_angle,
            canonical="1-0:81.7.4",
            slug="phase_angle_l1",
            name="Phase angle L1",
            unit="°",
            device_class=None,
            state_class="measurement",
            icon="mdi:angle-acute",
            suggested_display_precision=1,
            placeholders={},
            info=obis_angle.info,
        )

        obis_fw = OBIS(1, 0, 0, 2, 0)
        assert obis_fw.decode() == OBISMeasurement(
            code=obis_fw,
            canonical="1-0:0.2.0",
            slug="firmware_version",
            name="Firmware version",
            unit=None,
            device_class=None,
            state_class=None,
            icon="mdi:chip",
            suggested_display_precision=None,
            placeholders={},
            info=obis_fw.info,
        )

        obis_rssi = OBIS(0, 0, 96, 99, 0)
        assert obis_rssi.decode() == OBISMeasurement(
            code=obis_rssi,
            canonical="0-0:96.99.0",
            slug="rssi",
            name="RSSI",
            unit="dBm",
            device_class="signal_strength",
            state_class="measurement",
            icon="mdi:signal",
            suggested_display_precision=0,
            placeholders={},
            info=obis_rssi.info,
        )

    @pytest.mark.parametrize(
        ("code", "expected_canonical"),
        [
            ("1-0:99.99.99", "1-0:99.99.99"),
            ("1-0:81.7.99", "1-0:81.7.99"),
            ("1-0:0.2.1", "1-0:0.2.1"),
            ("1-0:96.1.1", "1-0:96.1.1"),
            ("1-0:1.8.0*1", "1-0:1.8.0*1"),
            ("7-0:3.0.0", "7-0:3.0.0"),
        ],
    )
    def test_decode_fallback_codes_as_unknown(self, code: str, expected_canonical: str) -> None:
        """Uncataloged codes, historic periods, and non-electricity mediums decode as unknown_code."""
        obis = OBIS.parse(code)
        assert obis is not None
        m = obis.decode()
        assert m.canonical == expected_canonical
        assert m.slug == "unknown_code"
        assert m.translation_key == "unknown_code"
        assert m.name == f"OBIS {expected_canonical}"
        assert m.placeholders == {"code": expected_canonical}
        assert m.info is None
        assert m.unit is None
        assert m.dlms_unit is None
        assert m.icon == "mdi:gauge"


class TestDLMSScaling:
    @pytest.mark.parametrize(
        ("raw_unit", "expected_unit"),
        [
            (DLMSUnit.WATT_HOUR, DLMSUnit.WATT_HOUR),
            (30, DLMSUnit.WATT_HOUR),
            ("30", DLMSUnit.WATT_HOUR),
            (" 32 ", DLMSUnit.VAR_HOUR),
            ("Wh", DLMSUnit.WATT_HOUR),
            ("VAh", DLMSUnit.VOLT_AMPERE_HOUR),
            ("varh", DLMSUnit.VAR_HOUR),
            ("W", DLMSUnit.WATT),
            ("VA", DLMSUnit.VOLT_AMPERE),
            ("var", DLMSUnit.VAR),
            ("A", DLMSUnit.AMPERE),
            ("V", DLMSUnit.VOLT),
            ("Hz", DLMSUnit.HERTZ),
            ("°", DLMSUnit.DEGREE),
            (25, DLMSUnit.JOULE),
            (26, DLMSUnit.JOULE_PER_HOUR),
            (34, DLMSUnit.COULOMB),
            ("J", DLMSUnit.JOULE),
            ("J/h", DLMSUnit.JOULE_PER_HOUR),
            ("C", DLMSUnit.COULOMB),
            ("dBm", DLMSUnit.DBM),
            (255, DLMSUnit.COUNT),
            (30.0, DLMSUnit.WATT_HOUR),
            (30.7, None),
            (None, None),
            (0, None),
            ("0", None),
            ("", None),
            ("unknown", None),
            (999, None),
            (True, None),
        ],
    )
    def test_dlms_unit_from_raw(self, raw_unit: float | str | DLMSUnit | None, expected_unit: DLMSUnit | None) -> None:
        assert DLMSUnit.from_raw(raw_unit) == expected_unit

    @pytest.mark.parametrize(
        ("code", "expected_dlms_unit"),
        [
            ("1-0:1.8.0", DLMSUnit.WATT_HOUR),
            ("1-0:9.8.0", DLMSUnit.VOLT_AMPERE_HOUR),
            ("1-0:3.8.0", DLMSUnit.VAR_HOUR),
            ("1-0:16.7.0", DLMSUnit.WATT),
            ("1-0:9.7.0", DLMSUnit.VOLT_AMPERE),
            ("1-0:3.7.0", DLMSUnit.VAR),
            ("1-0:31.7.0", DLMSUnit.AMPERE),
            ("1-0:32.7.0", DLMSUnit.VOLT),
            ("1-0:14.7.0", DLMSUnit.HERTZ),
            ("1-0:81.7.4", DLMSUnit.DEGREE),
            ("0-0:96.99.0", DLMSUnit.DBM),
            ("1-0:13.7.0", DLMSUnit.COUNT),
            ("1-0:0.2.0", None),
            ("1-0:99.99.99", None),
        ],
    )
    def test_dlms_unit_resolution(self, code: str, expected_dlms_unit: DLMSUnit | None) -> None:
        obis = OBIS.parse(code)
        assert obis is not None
        assert obis.dlms_unit == expected_dlms_unit
        assert obis.decode().dlms_unit == expected_dlms_unit

    @pytest.mark.parametrize(
        ("code", "raw_value", "scaler", "dlms_unit", "expected"),
        [
            # Energy registers (Wh/VAh/varh -> kWh/kVAh/kvarh)
            ("1-0:1.8.0", "12345678", -1, 30, Decimal("1234.5678")),
            ("1-0:1.8.0", "1337420000", "-3", "30", Decimal("1337.42")),
            ("1-0:1.8.0", 10000, -1, None, Decimal("1.0")),
            ("1-0:1.8.0", 12, 4, 30, Decimal("120.0")),
            ("1-0:3.8.0", "100000", "-1", "32", Decimal("10.0")),
            ("1-0:9.8.0", "50000", -1, "VAh", Decimal("5.0")),
            # Unrecognised gateway unit falls back to the catalog unit (Wh -> kWh)
            ("1-0:1.8.0", "1000", 0, 56, Decimal("1.0")),
            ("1-0:1.8.0", "1000", 0, 30.7, Decimal("1.0")),
            # Non-energy registers (scaled by 10**scaler without /1000)
            ("1-0:16.7.0", "450", "0", "27", Decimal("450.0")),
            ("1-0:16.7.0", "450", None, None, Decimal("450.0")),
            ("1-0:32.7.0", "2301", "-1", "35", Decimal("230.1")),
            ("1-0:31.7.0", "512", -2, 33, Decimal("5.12")),
            ("0-0:96.99.0", "-50", 0, 70, Decimal("-50.0")),
            # Uncataloged register with explicit or absent DLMS unit
            ("1-0:99.8.0", "10000", -1, 30, Decimal("1.0")),
            ("1-0:99.7.0", "100", -1, None, Decimal("10.0")),
            # Decimal input
            ("1-0:1.8.0", Decimal("12345678.5"), -1, 30, Decimal("1234.56785")),
        ],
    )
    def test_scale_value(
        self,
        code: str,
        raw_value: str | float | Decimal,
        scaler: int | str | None,
        dlms_unit: float | str | DLMSUnit | None,
        expected: Decimal,
    ) -> None:
        obis = OBIS.parse(code)
        assert obis is not None
        assert obis.scale_value(raw_value, scaler, dlms_unit) == expected

    def test_scale_value_preserves_digits(self) -> None:
        obis = OBIS.parse("1-0:1.8.0")
        assert obis is not None

        result = obis.scale_value("9007199254740993", 0, 30)

        assert result == Decimal("9007199254740.993")
        assert isinstance(result, Decimal)

    @pytest.mark.parametrize(
        ("code", "dlms_unit", "expected"),
        [
            ("1-0:1.8.0", 30, UnitValidation.MATCH),
            ("1-0:1.8.0", "Wh", UnitValidation.MATCH),
            ("1-0:1.8.0", 35, UnitValidation.MISMATCH),
            ("1-0:1.8.0", None, UnitValidation.MISSING),
            ("1-0:1.8.0", 0, UnitValidation.MISSING),
            ("1-0:1.8.0", "", UnitValidation.MISSING),
            ("1-0:1.8.0", "0", UnitValidation.MISSING),
            ("1-0:1.8.0", 56, UnitValidation.UNKNOWN),
            ("1-0:1.8.0", True, UnitValidation.UNKNOWN),
            ("1-0:99.8.0", 30, UnitValidation.NO_EXPECTATION),
            ("1-0:0.2.0", None, UnitValidation.MISSING),
            ("1-0:0.2.0", 30, UnitValidation.NO_EXPECTATION),
        ],
    )
    def test_validate_unit(
        self,
        code: str,
        dlms_unit: float | str | DLMSUnit | None,
        *,
        expected: UnitValidation,
    ) -> None:
        obis = OBIS.parse(code)
        assert obis is not None

        assert obis.validate_unit(dlms_unit) is expected

    def test_scale_value_validate_unit_accepts_matching_unit(self) -> None:
        obis = OBIS.parse("1-0:1.8.0")
        assert obis is not None

        assert obis.scale_value("12345678", -1, 30, validate_unit=True) == Decimal("1234.5678")

    @pytest.mark.parametrize(
        ("dlms_unit", "message"),
        [
            (35, "does not match expected WATT_HOUR"),
            (56, "Unknown DLMS unit"),
        ],
    )
    def test_scale_value_validate_unit_rejects_mismatched_or_unknown_unit(
        self,
        dlms_unit: int | None,
        message: str,
    ) -> None:
        obis = OBIS.parse("1-0:1.8.0")
        assert obis is not None

        with pytest.raises(ValueError, match=message):
            obis.scale_value("1000", 0, dlms_unit, validate_unit=True)

    @pytest.mark.parametrize("dlms_unit", [None, 0, "", "0"])
    def test_scale_value_validate_unit_allows_missing_unit(
        self,
        dlms_unit: float | str | DLMSUnit | None,
    ) -> None:
        obis = OBIS.parse("1-0:1.8.0")
        assert obis is not None

        assert obis.scale_value("1000", 0, dlms_unit, validate_unit=True) == Decimal("1.0")
