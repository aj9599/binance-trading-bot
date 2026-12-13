"""Settings that can be changed in the dashboard (saved in the database).

The .env values are the defaults. Whatever is saved here overrides them, without a
restart. Spot and futures each have their own database and so their own settings.
The API key, the mode (demo/live) and the live confirmation stay in .env only.
"""
from .config import MAX_LEVERAGE, Settings

# name -> (type, min, max). Fractions are stored as fractions (0.06 = 6%).
LIMITS = {
    "max_capital": (float, 0.0, 1_000_000.0),
    "profit_out_pct": (float, 0.0, 1.0),
    "leverage": (int, 1, MAX_LEVERAGE),
    "allow_short": (bool, None, None),
    "risk_per_trade": (float, 0.001, 0.10),
    "max_position_pct": (float, 0.05, 3.0),
    "max_open_positions": (int, 1, 5),
    "max_daily_loss_pct": (float, 0.01, 0.30),
    "max_drawdown_pct": (float, 0.05, 0.80),
}
RISK_FIELDS = ("risk_per_trade", "max_position_pct", "max_open_positions", "max_daily_loss_pct", "max_drawdown_pct")
LABELS = {
    "max_capital": "Kapital für den Bot", "profit_out_pct": "Gewinn beiseitelegen", "leverage": "Hebel", "allow_short": "Short erlaubt",
    "risk_per_trade": "Risiko pro Trade", "max_position_pct": "Max. Positionsgrösse",
    "max_open_positions": "Max. offene Positionen", "max_daily_loss_pct": "Tageslimit",
    "max_drawdown_pct": "Max. Rückgang",
}


def current(cfg: Settings) -> dict:
    out = {"max_capital": cfg.max_capital, "profit_out_pct": cfg.profit_out_pct,
           "leverage": cfg.leverage, "allow_short": cfg.allow_short}
    out.update({k: getattr(cfg.risk, k) for k in RISK_FIELDS})
    return out


def remember_env(cfg: Settings):
    """Keep the .env values once, so the dashboard can show and restore them."""
    if not hasattr(cfg, "env_defaults"):
        cfg.env_defaults = current(cfg)
    return cfg.env_defaults


def validate(data: dict) -> dict:
    """Cleaned values, or ValueError with a German message."""
    out = {}
    for k, v in data.items():
        if k not in LIMITS:
            raise ValueError(f"Unbekannte Einstellung: {k}")
        typ, lo, hi = LIMITS[k]
        if typ is bool:
            v = bool(v)
        else:
            try:
                v = typ(v)
            except (TypeError, ValueError):
                raise ValueError(f"{LABELS[k]}: ungültige Zahl.")
            if not lo <= v <= hi:
                fmt = (lambda x: f"{x * 100:g} %") if typ is float and k != "max_capital" else (lambda x: f"{x:g}")
                raise ValueError(f"{LABELS[k]} muss zwischen {fmt(lo)} und {fmt(hi)} liegen.")
        out[k] = v
    return out


def effective(cfg: Settings, store) -> dict:
    """.env defaults + saved dashboard values, without touching cfg."""
    eff = dict(remember_env(cfg))
    saved = {k: v for k, v in (store.get("settings") or {}).items() if k in LIMITS}   # e.g. drop pre-2.0 "market"
    try:
        eff.update(validate(saved))
    except ValueError:
        pass   # a bad saved value never breaks the bot: fall back to .env
    return eff


def apply(cfg: Settings, store) -> dict:
    """Put .env defaults + saved dashboard values into cfg. Returns the effective settings."""
    eff = effective(cfg, store)
    cfg.leverage, cfg.allow_short, cfg.max_capital = eff["leverage"], eff["allow_short"], eff["max_capital"]
    cfg.profit_out_pct = eff["profit_out_pct"]
    for k in RISK_FIELDS:
        setattr(cfg.risk, k, eff[k])
    return eff
