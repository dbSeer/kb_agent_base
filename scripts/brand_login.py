"""Style the Cognito Managed Login page to match the demo app.

    python scripts/brand_login.py [industry]       # AWS_PROFILE and COGNITO_* from .env

Reads the industry's `auth:` block and `product.name`, starts from Cognito's
current merged settings and overrides colours, header, logo and favicon with
the app's palette (app/static/index.html :root). Safe to re-run.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import core  # noqa: E402  (also loads .env)

ROOT = Path(__file__).resolve().parent.parent

# The app's palette, light / dark (index.html :root and [data-theme=dark]).
L = dict(bg="f5f6f8", panel="ffffff", ink="1f2733", muted="5d6877", line="dde1e7",
         brand="2b3341", accent="f5821f", accent_hover="e0700f", accent_active="c9620a",
         link="9a4a05")
D = dict(bg="14181f", panel="1c222b", ink="e4e8ee", muted="98a3b2", line="2f3742",
         brand="0f1318", accent="f5821f", accent_hover="ff9a45", accent_active="e0700f",
         link="ffb877")

ICON = ('<path d="M12 21s-7-4.4-7-10.2A4.3 4.3 0 0 1 12 8a4.3 4.3 0 0 1 7 2.8C19 16.6 12 21 12 21z"/>'
        '<path d="M12 11v5M9.5 13.5h5"/>')


def tile(x: float, y: float, size: float) -> str:
    s = size / 24 * 0.6
    off = size * 0.2
    return (f'<rect x="{x}" y="{y}" width="{size}" height="{size}" rx="{size * 0.28}" fill="#{L["accent"]}"/>'
            f'<g transform="translate({x + off} {y + off}) scale({s})" fill="none" stroke="#fff" '
            f'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">{ICON}</g>')


def svg(w: int, h: int, body: str) -> bytes:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            f'{body}</svg>').encode()


FONT = 'font-family="system-ui,-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif"'


def _lines(name: str) -> list[str]:
    """Split the product name in two roughly equal lines (logos max 4:1)."""
    words = name.split()
    best = min(range(1, len(words)), key=lambda i: abs(len(" ".join(words[:i])) - len(" ".join(words[i:]))),
               default=len(words))
    return [" ".join(words[:best]), " ".join(words[best:])] if len(words) > 1 else [name]


def header_logo(name: str) -> bytes:
    """Icon tile + name on two lines, white on the slate header."""
    lines = _lines(name)
    w = max(4 * 48, 60 + int(max(map(len, lines)) * 10.5))
    h = max(48, -(-w // 4))
    text = "".join(f'<text x="56" y="{h / 2 - 3 + i * 20 - (len(lines) - 1) * 4}" fill="#fff" {FONT} '
                   f'font-size="17" font-weight="600">{t}</text>' for i, t in enumerate(lines))
    return svg(w, h, tile(2, (h - 44) / 2, 44) + text)


def form_logo(name: str, ink: str) -> bytes:
    """Icon tile above the product name, inside the sign-in card."""
    w, h = 300, 104
    text = (f'<text x="{w / 2}" y="96" text-anchor="middle" fill="#{ink}" {FONT} '
            f'font-size="20" font-weight="600">{name}</text>')
    return svg(w, h, tile((w - 60) / 2, 0, 60) + text)


def c(hex6: str) -> str:
    return hex6 + "ff"


def btn(bg, hover, active, text="ffffff"):
    return {"defaults": {"backgroundColor": c(bg), "textColor": c(text)},
            "hover": {"backgroundColor": c(hover), "textColor": c(text)},
            "active": {"backgroundColor": c(active), "textColor": c(text)}}


def apply(s: dict) -> dict:
    comp, cls, cat = s["components"], s["componentClasses"], s["categories"]
    for mode, p in (("lightMode", L), ("darkMode", D)):
        dis = comp["primaryButton"][mode]["disabled"]
        comp["primaryButton"][mode] = {**btn(p["accent"], p["accent_hover"], p["accent_active"]),
                                       "disabled": dis}
        comp["secondaryButton"][mode] = {
            "defaults": {"backgroundColor": c(p["panel"]), "borderColor": c(p["line"]), "textColor": c(p["ink"])},
            "hover": {"backgroundColor": c(p["bg"]), "borderColor": c(p["accent"]), "textColor": c(p["ink"])},
            "active": {"backgroundColor": c(p["bg"]), "borderColor": c(p["accent"]), "textColor": c(p["ink"])}}
        comp["form"][mode] = {"backgroundColor": c(p["panel"]), "borderColor": c(p["line"])}
        comp["pageBackground"][mode] = {"color": c(p["bg"])}
        comp["pageText"][mode] = {"bodyColor": c(p["muted"]), "headingColor": c(p["ink"]),
                                  "descriptionColor": c(p["muted"])}
        comp["pageHeader"][mode] = {"borderColor": c(p["brand"]), "background": {"color": c(p["brand"])}}
        comp["pageFooter"][mode] = {"borderColor": c(p["line"]), "background": {"color": c(p["bg"])}}
        cls["input"][mode]["defaults"] = {"backgroundColor": c(p["panel"]), "borderColor": c(p["line"])}
        cls["input"][mode]["placeholderColor"] = c(p["muted"])
        cls["inputLabel"][mode] = {"textColor": c(p["ink"])}
        cls["focusState"][mode] = {"borderColor": c(p["accent"])}
        cls["link"][mode] = {"defaults": {"textColor": c(p["link"])}, "hover": {"textColor": c(p["accent"])}}
        cls["divider"][mode] = {"borderColor": c(p["line"])}
        sel = cls["optionControls"][mode].setdefault("selected", {})
        sel.update({"backgroundColor": c(p["accent"]), "foregroundColor": c("ffffff")})
        cls["dropDown"][mode]["match"] = {"itemBackgroundColor": c(p["bg"]), "itemTextColor": c(p["link"])}
        cls["dropDown"][mode]["hover"]["itemTextColor"] = c(p["ink"])
    comp["pageBackground"]["image"] = {"enabled": False}
    comp["pageHeader"]["logo"] = {"location": "START", "enabled": True}
    comp["form"]["logo"] = {"location": "CENTER", "position": "TOP", "enabled": True, "formInclusion": "IN"}
    comp["form"]["borderRadius"] = 14.0
    cls["input"]["borderRadius"] = 10.0
    cls["buttons"]["borderRadius"] = 10.0
    comp["favicon"] = {"enabledTypes": ["SVG"]}
    cat["global"].update({"colorSchemeMode": "DYNAMIC", "pageHeader": {"enabled": True},
                          "pageFooter": {"enabled": False}})
    cat["form"]["displayGraphics"] = False
    return s


def main() -> None:
    industry = sys.argv[1] if len(sys.argv) > 1 else "health-insurance"
    cfg = core.config(industry)
    a, name = cfg["auth"], cfg["product"]["name"]
    idp = boto3.client("cognito-idp", region_name=a.get("region") or cfg["aws"]["region"])
    pool, client = a["user_pool_id"], a["client_id"]
    cur = idp.describe_managed_login_branding_by_client(
        UserPoolId=pool, ClientId=client, ReturnMergedResources=True)["ManagedLoginBranding"]
    assets = [{"Category": cat, "ColorMode": mode, "Extension": "SVG", "Bytes": data}
              for cat, mode, data in (
                  ("PAGE_HEADER_LOGO", "DYNAMIC", header_logo(name)),
                  ("FORM_LOGO", "LIGHT", form_logo(name, L["ink"])),
                  ("FORM_LOGO", "DARK", form_logo(name, D["ink"])),
                  ("FAVICON_SVG", "DYNAMIC", svg(32, 32, tile(0, 0, 32))))]
    idp.update_managed_login_branding(
        UserPoolId=pool, ManagedLoginBrandingId=cur["ManagedLoginBrandingId"],
        UseCognitoProvidedValues=False, Settings=apply(cur["Settings"]), Assets=assets)
    print(f"Managed Login styled for {name} ({pool})")


if __name__ == "__main__":
    main()
