"""Parser y armado del tipo de cambio (BCR + respaldo Hacienda). Sin red."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
import tipocambio

FIXTURE = Path(__file__).parent / "fixtures" / "bcr-comercial-indicadores.html"
NOW = datetime(2026, 12, 1, 10, 20, tzinfo=timezone.utc)


def test_parse_bcr_from_saved_html():
    html = FIXTURE.read_text(encoding="utf-8")
    assert tipocambio.parse_bcr(html) == (436.0, 450.0)


def test_parse_bcr_from_visible_text_without_ids():
    html = "<p>TIPOS DE CAMBIO: DOLAR Compra ¢ 436.00 | Venta ¢ 450.00</p>"
    assert tipocambio.parse_bcr(html) == (436.0, 450.0)


def test_parse_bcr_rejects_captcha_page():
    with pytest.raises(ValueError, match="bloqueo"):
        tipocambio.parse_bcr("<title>Radware Bot Manager Captcha</title><div>no rates</div>")


def test_parse_bcr_rejects_missing_rates():
    with pytest.raises(ValueError, match="no se encontraron"):
        tipocambio.parse_bcr("<html><body>Iniciar Sesion</body></html>")


@pytest.mark.parametrize(
    "html,match",
    [
        ("<span id='footerCompraDolar'>¢ 10.00</span><span id='footerVentaDolar'>¢ 12.00</span>", "fuera de rango"),
        ("<span id='footerCompraDolar'>¢ 436.00</span><span id='footerVentaDolar'>¢ 420.00</span>", "venta menor"),
        ("<span id='footerCompraDolar'>¢ 436.00</span><span id='footerVentaDolar'>¢ 550.00</span>", "diferencial"),
    ],
)
def test_parse_bcr_rejects_implausible_values(html, match):
    with pytest.raises(ValueError, match=match):
        tipocambio.parse_bcr(html)


def _hacienda_json():
    return {
        "dolar": {
            "venta": {"fecha": "2026-12-01", "valor": 445.39},
            "compra": {"fecha": "2026-12-01", "valor": 439.39},
        },
        "euro": {"fecha": "2026-11-30", "dolares": 1.0891, "colones": 485.07},
    }


def test_build_uses_bcr_and_keeps_euro_from_hacienda():
    html = FIXTURE.read_text(encoding="utf-8")

    def fake_text(url):
        assert url == tipocambio.BCR_URL
        return html

    def fake_json(url):
        assert url == tipocambio.HACIENDA
        return _hacienda_json()

    with patch.object(tipocambio, "fetch_text", fake_text), patch.object(tipocambio, "fetch_json", fake_json):
        data, report = tipocambio.build(NOW)

    assert report["bcr"] == "ok" and report["hacienda"] == "ok" and report["fuente"] == "bcr"
    assert data["dolar"]["compra"] == 436.0
    assert data["dolar"]["venta"] == 450.0
    assert data["dolar"]["fuenteId"] == "bcr"
    assert data["dolar"]["titulo"] == "Dólar Banco de Costa Rica (ventanilla)"
    assert data["dolar"]["fecha"] == "2026-12-01"  # 10:20 UTC = 4:20 a. m. CR
    assert "cambioVenta" not in data["dolar"]  # primera lectura, sin historial BCR
    assert data["euro"]["colones"] == 485.07
    assert data["ultimoBcr"]["venta"] == 450.0


def test_build_arrow_uses_previous_bcr_from_noticias_json():
    html = FIXTURE.read_text(encoding="utf-8")
    previous = {
        "exchange": {
            "dolar": {
                "compra": 435.0,
                "venta": 449.0,
                "fecha": "2026-11-30",
                "fuenteId": "bcr",
            }
        }
    }
    with patch.object(tipocambio, "fetch_text", lambda url: html), patch.object(
        tipocambio, "fetch_json", lambda url: _hacienda_json()
    ):
        data, _ = tipocambio.build(NOW, previous)
    assert data["dolar"]["cambioCompra"] == 1.0
    assert data["dolar"]["cambioVenta"] == 1.0
    assert data["dolar"]["anterior"]["venta"] == 449.0


def test_build_does_not_compare_bcr_against_old_bccr_source():
    html = FIXTURE.read_text(encoding="utf-8")
    previous = {
        "exchange": {
            "dolar": {
                "compra": 440.18,
                "venta": 447.41,
                "fecha": "2026-11-30",
                "fuente": "Banco Central de Costa Rica (vía TipoCambioCR)",
            }
        }
    }
    with patch.object(tipocambio, "fetch_text", lambda url: html), patch.object(
        tipocambio, "fetch_json", lambda url: _hacienda_json()
    ):
        data, _ = tipocambio.build(NOW, previous)
    assert "cambioVenta" not in data["dolar"]


def test_build_falls_back_to_hacienda_when_bcr_fails():
    def boom(url):
        raise RuntimeError("conexión rechazada")

    with patch.object(tipocambio, "fetch_text", boom), patch.object(
        tipocambio, "fetch_json", lambda url: _hacienda_json()
    ):
        data, report = tipocambio.build(NOW)
    assert report["fuente"] == "hacienda"
    assert "conexión rechazada" in report["bcr"]
    assert data["dolar"]["compra"] == 439.39
    assert data["dolar"]["venta"] == 445.39
    assert data["dolar"]["titulo"] == "Referencia BCCR vía Hacienda"
    assert data["dolar"]["fuenteId"] == "hacienda"
    assert data["euro"]["colones"] == 485.07


def test_build_carries_ultimo_bcr_across_a_hacienda_fallback():
    previous = {
        "exchange": {
            "dolar": {"compra": 436.0, "venta": 450.0, "fecha": "2026-12-01", "fuenteId": "bcr"},
            "ultimoBcr": {"compra": 436.0, "venta": 450.0, "fecha": "2026-12-01"},
        }
    }
    with patch.object(tipocambio, "fetch_text", side_effect=RuntimeError("fallo")), patch.object(
        tipocambio, "fetch_json", lambda url: _hacienda_json()
    ):
        data, report = tipocambio.build(NOW, previous)
    assert report["fuente"] == "hacienda"
    assert "cambioVenta" not in data["dolar"]  # no comparar referencia con ventanilla
    assert data["ultimoBcr"]["venta"] == 450.0


def test_build_restores_bcr_arrow_from_carried_ultimo_bcr():
    html = FIXTURE.read_text(encoding="utf-8")
    previous = {
        "exchange": {
            "dolar": {
                "compra": 439.39,
                "venta": 445.39,
                "fecha": "2026-12-01",
                "fuenteId": "hacienda",
            },
            "ultimoBcr": {"compra": 435.0, "venta": 449.0, "fecha": "2026-11-30"},
        }
    }
    with patch.object(tipocambio, "fetch_text", lambda url: html), patch.object(
        tipocambio, "fetch_json", lambda url: _hacienda_json()
    ):
        data, _ = tipocambio.build(NOW, previous)
    assert data["dolar"]["fuenteId"] == "bcr"
    assert data["dolar"]["cambioVenta"] == 1.0


def test_source_module_does_not_call_tipocambiocr():
    src = Path(tipocambio.__file__).read_text(encoding="utf-8")
    assert "tipocambiocr" not in src.lower()
