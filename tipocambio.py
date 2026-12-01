"""Tipo de cambio dólar/colón (y euro) para el encabezado.

Fuentes:
- Dólar (principal): ventanilla del Banco de Costa Rica, leída con un GET
  de la página pública de BCR Comercial (HTML). No usa cookies, tokens ni
  credenciales. Si esa página no responde o el HTML cambia, se usa la
  referencia del Banco Central vía el Ministerio de Hacienda.
- Euro: API del Ministerio de Hacienda (api.hacienda.go.cr/indicadores/tc).
Las cifras salen tal cual de esas fuentes; si el dólar falla del todo, se
omite el bloque y el resto de la actualización sigue igual.
"""
from __future__ import annotations

import json
import re
import urllib.request
from datetime import datetime, timedelta, timezone

UA = "Mozilla/5.0 (compatible; noticias-app; +https://kbpsy505.github.io/noticias-app/)"
BCR_URL = (
    "https://bcrcomercial.bancobcr.com/bcr.comercial.clientes"
    "/Paginas/Usuario/frmIngresoUsuarios.aspx"
)
BCR_CREDIT_URL = "https://www.bancobcr.com/"
HACIENDA = "https://api.hacienda.go.cr/indicadores/tc"
CR = timezone(timedelta(hours=-6))
MAX_BODY = 8_000_000
# Rango plausible del USD/CRC en ventanilla o de referencia (evita basura
# si el HTML cambia o se lee un captcha). El diferencial de un banco no
# suele ser enorme respecto de su propia compra.
MIN_RATE = 250.0
MAX_RATE = 900.0
MAX_SPREAD = 80.0

RE_ID_COMPRA = re.compile(
    r'id=["\']footerCompraDolar["\'][^>]*>([^<]+)', re.I
)
RE_ID_VENTA = re.compile(
    r'id=["\']footerVentaDolar["\'][^>]*>([^<]+)', re.I
)
RE_TEXT = re.compile(
    r"DOLAR\s*Compra\s*¢?\s*([\d.,]+)\s*(?:\||&nbsp;|\s)*Venta\s*¢?\s*([\d.,]+)",
    re.I,
)


def fetch(url, accept="text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read(8_000_001)
    if len(data) > MAX_BODY:
        raise ValueError("respuesta demasiado grande")
    return data


def fetch_json(url):
    return json.loads(fetch(url, accept="application/json").decode("utf-8"))


def fetch_text(url):
    return fetch(url).decode("utf-8", errors="replace")


def parse_crc(raw):
    s = (raw or "").strip()
    s = s.replace("¢", "").replace("\xa0", "").replace(" ", "")
    if not s:
        raise ValueError("monto vacío")
    if s.count(",") == 1 and s.count(".") == 0:
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    return float(s)


def validate_rates(compra, venta):
    if not (MIN_RATE <= compra <= MAX_RATE and MIN_RATE <= venta <= MAX_RATE):
        raise ValueError(f"tasa fuera de rango: compra={compra} venta={venta}")
    if venta < compra:
        raise ValueError(f"venta menor que compra: {venta} < {compra}")
    if (venta - compra) > MAX_SPREAD:
        raise ValueError(f"diferencial demasiado amplio: {venta - compra}")
    return compra, venta


def parse_bcr(html):
    """Extrae compra/venta del HTML público de BCR Comercial."""
    if not html or "Radware Bot Manager Captcha" in html:
        raise ValueError("no hay tasas del BCR (página vacía o bloqueo)")
    compra_m = RE_ID_COMPRA.search(html)
    venta_m = RE_ID_VENTA.search(html)
    if compra_m and venta_m:
        compra, venta = parse_crc(compra_m.group(1)), parse_crc(venta_m.group(1))
    else:
        text_m = RE_TEXT.search(re.sub(r"<[^>]+>", " ", html))
        if not text_m:
            raise ValueError("no se encontraron compra y venta del dólar en el HTML")
        compra, venta = parse_crc(text_m.group(1)), parse_crc(text_m.group(2))
    return validate_rates(compra, venta)


def _prev_exchange(previous):
    if not isinstance(previous, dict):
        return {}
    ex = previous.get("exchange")
    if isinstance(ex, dict):
        return ex
    if "dolar" in previous:
        return previous
    return {}


def _attach_history(out, prev_ex):
    d = out.get("dolar")
    if not d:
        return
    if d.get("fuenteId") == "bcr":
        out["ultimoBcr"] = {
            "compra": d["compra"],
            "venta": d["venta"],
            "fecha": d.get("fecha"),
            "consultado": out.get("consultado"),
        }
    elif prev_ex.get("ultimoBcr"):
        out["ultimoBcr"] = prev_ex["ultimoBcr"]

    prev = None
    if d.get("fuenteId") == "bcr":
        prev_d = prev_ex.get("dolar") or {}
        if prev_d.get("fuenteId") == "bcr":
            prev = prev_d
        elif prev_ex.get("ultimoBcr"):
            prev = prev_ex["ultimoBcr"]
    else:
        prev_d = prev_ex.get("dolar") or {}
        if prev_d.get("fuenteId") == d.get("fuenteId"):
            prev = prev_d
    if not prev or prev.get("compra") is None or prev.get("venta") is None:
        return
    d["anterior"] = {
        "fecha": prev.get("fecha"),
        "compra": prev["compra"],
        "venta": prev["venta"],
        "consultado": prev.get("consultado"),
    }
    d["cambioVenta"] = round(d["venta"] - prev["venta"], 2)
    d["cambioCompra"] = round(d["compra"] - prev["compra"], 2)


def build(now, previous=None):
    out, report = {"pair": "USD/CRC"}, {}
    cr_today = now.astimezone(CR).strftime("%Y-%m-%d")
    try:
        html = fetch_text(BCR_URL)
        compra, venta = parse_bcr(html)
        out["dolar"] = {
            "compra": compra,
            "venta": venta,
            "fecha": cr_today,
            "fuente": "Banco de Costa Rica (ventanilla)",
            "fuenteUrl": BCR_CREDIT_URL,
            "fuenteId": "bcr",
            "titulo": "Dólar Banco de Costa Rica (ventanilla)",
        }
        report["bcr"] = "ok"
    except Exception as exc:  # noqa: BLE001
        report["bcr"] = f"{type(exc).__name__}: {exc}"

    try:
        h = fetch_json(HACIENDA)
        e = h["euro"]
        out["euro"] = {
            "colones": e["colones"],
            "dolares": e["dolares"],
            "fecha": e["fecha"],
            "fuente": "Ministerio de Hacienda",
            "fuenteUrl": "https://api.hacienda.go.cr/indicadores/tc/euro",
        }
        if "dolar" not in out:
            d = h["dolar"]
            out["dolar"] = {
                "compra": d["compra"]["valor"],
                "venta": d["venta"]["valor"],
                "fecha": d["venta"]["fecha"] or d["compra"]["fecha"],
                "fuente": "Banco Central de Costa Rica (vía Hacienda)",
                "fuenteUrl": HACIENDA,
                "fuenteId": "hacienda",
                "titulo": "Referencia BCCR vía Hacienda",
            }
        report["hacienda"] = "ok"
    except Exception as exc:  # noqa: BLE001
        report["hacienda"] = f"{type(exc).__name__}: {exc}"

    out["consultado"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    _attach_history(out, _prev_exchange(previous))
    report["fuente"] = (out.get("dolar") or {}).get("fuenteId")
    return (out if "dolar" in out else None), report


if __name__ == "__main__":
    data, rep = build(datetime.now(timezone.utc))
    print(json.dumps(rep, ensure_ascii=False))
    print(json.dumps(data, ensure_ascii=False, indent=1)[:2500])
