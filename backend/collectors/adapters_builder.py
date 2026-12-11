"""Declarative registrar adapter configuration builder (NO executable JS)."""

from __future__ import annotations

from typing import Any

from .base import utc_now_iso


def _manual_adapter(name: str, hosts: list[str]) -> dict[str, Any]:
    """Declarative manual/guided WebView adapter without executable JS."""
    return {
        "name": name,
        "hosts": hosts,
        "mode": "pan",
        "supported_modes": ["pan", "app_no", "dp_id"],
        "fields": {},
        "result": {
            "container": "",
            "allotted_regex": r"(?i)allot(?:ted)?\s*[:-]?\s*(\d+)",
            "not_allotted_regex": r"(?i)not\s+allot|no\s+record",
        },
        "min_app_version": "1.0.0",
        "needs_manual_default": True,
    }


def build_adapters_payload() -> dict[str, Any]:
    """Returns declarative CSS-selector + regex configs for Indian IPO registrars."""
    return {
        "version": 9,
        "generated_at": utc_now_iso(),
        "adapters": {
            "kfintech": {
                "name": "KFin Technologies",
                "hosts": [
                    "ipostatus.kfintech.com",
                    "ris.kfintech.com",
                    "0uz601ms56.execute-api.ap-south-1.amazonaws.com",
                ],
                "mode": "pan",
                "supported_modes": ["pan", "app_no", "dp_id"],
                "fields": {
                    "ipo": "#ddl_ipo",
                    "pan": "#txt_pan",
                    "app_no": "#txt_appno",
                    "dp_id": "#txt_dpid",
                    "captcha": "#txt_captcha",
                    "submit": "#btn_submit",
                },
                "result": {
                    "container": "#result_panel",
                    "allotted_regex": r"(?i)allot(?:ted)?\s*[:-]?\s*(\d+)",
                    "not_allotted_regex": r"(?i)not\s+allot|no\s+record|0\s+shares",
                },
                "min_app_version": "1.0.0",
                "needs_manual_default": False,
            },
            "mufg_intime": {
                "name": "MUFG Intime India (formerly Link Intime)",
                "hosts": ["in.mpms.mufg.com", "webnew.in.mpms.mufg.com", "linkintime.co.in"],
                "mode": "pan",
                "supported_modes": ["pan", "app_no", "dp_id"],
                "fields": {
                    "ipo": "#ddlCompany",
                    "pan": "#txtPAN",
                    "app_no": "#txtAppNo",
                    "dp_id": "#txtDPID",
                    "captcha": "#txtCaptcha",
                    "submit": "#btnSearch",
                },
                "result": {
                    "container": "#pnlResult",
                    "allotted_regex": r"(?i)allot(?:ted)?\s*(?:shares|lots)?\s*[:-]?\s*(\d+)",
                    "not_allotted_regex": r"(?i)not\s+allot|no\s+record\s+found|sorry",
                },
                "min_app_version": "1.0.0",
                "needs_manual_default": False,
            },
            "bigshare": {
                "name": "Bigshare Services",
                "hosts": ["ipo.bigshareonline.com"],
                "mode": "pan",
                "supported_modes": ["pan", "app_no", "dp_id"],
                "fields": {
                    "ipo": "#ddlcompany",
                    "pan": "#txtpan",
                    "app_no": "#txtappno",
                    "dp_id": "#txtdpid",
                    "captcha": "#txtcaptcha",
                    "submit": "#btnsearch",
                },
                "result": {
                    "container": "#divResult",
                    "allotted_regex": r"(?i)allot(?:ted)?\s*[:-]?\s*(\d+)",
                    "not_allotted_regex": r"(?i)not\s+allot|no\s+data",
                },
                "min_app_version": "1.0.0",
                "needs_manual_default": False,
            },
            "skyline": {
                "name": "Skyline Financial Services",
                "hosts": ["www.skylinerta.com", "skylinerta.com"],
                "mode": "pan",
                "supported_modes": ["pan", "app_no"],
                "fields": {
                    "ipo": "select[name='company']",
                    "pan": "input[name='pan']",
                    "app_no": "input[name='appno']",
                    "captcha": "input[name='captcha']",
                    "submit": "button[type='submit'], input[type='submit']",
                },
                "result": {
                    "container": ".allotment-result, #result",
                    "allotted_regex": r"(?i)allot(?:ted)?\s*[:-]?\s*(\d+)",
                    "not_allotted_regex": r"(?i)not\s+allot|no\s+record",
                },
                "min_app_version": "1.0.0",
                "needs_manual_default": False,
            },
            "cameo": {
                "name": "Cameo Corporate Services",
                "hosts": ["ipo.cameoindia.com"],
                "mode": "pan",
                "supported_modes": ["pan", "app_no"],
                "fields": {
                    "ipo": "#drpCompany",
                    "pan": "#txtPAN",
                    "app_no": "#txtAppNo",
                    "captcha": "#txtCaptcha",
                    "submit": "#btnSubmit",
                },
                "result": {
                    "container": "#lblResult, #resultBox",
                    "allotted_regex": r"(?i)allot(?:ted)?\s*[:-]?\s*(\d+)",
                    "not_allotted_regex": r"(?i)not\s+allot|no\s+record",
                },
                "min_app_version": "1.0.0",
                "needs_manual_default": False,
            },
            "purva": _manual_adapter("Purva Sharegistry", ["www.purvashare.com", "purvashare.com"]),
            "maashitla": _manual_adapter("Maashitla Securities", ["maashitla.com", "www.maashitla.com"]),
            "integrated": _manual_adapter(
                "Integrated Registry",
                ["www.integratedregistry.in", "integratedregistry.in", "ipostatus.integratedregistry.in"],
            ),
            "generic_manual": _manual_adapter(
                "Generic Manual Fallback",
                [
                    "www.purvashare.com",
                    "purvashare.com",
                    "maashitla.com",
                    "www.maashitla.com",
                    "www.integratedregistry.in",
                    "integratedregistry.in",
                    "ipostatus.integratedregistry.in",
                ],
            ),
        },
    }


def validate_adapters_payload(data: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("adapters"), dict):
        return ["adapters payload must have 'adapters' object"]
    for key, cfg in data["adapters"].items():
        if not isinstance(cfg.get("hosts"), list) or not cfg["hosts"]:
            errors.append(f"Adapter {key} missing non-empty hosts allowlist")
        if cfg.get("mode") not in ("pan", "app_no", "dp_id"):
            errors.append(f"Adapter {key} invalid mode {cfg.get('mode')}")
        # Ensure no executable JS fields snuck in
        serialized = str(cfg).lower()
        if "<script" in serialized or "function(" in serialized or "eval(" in serialized:
            errors.append(f"Adapter {key} contains disallowed executable script")
    return errors
