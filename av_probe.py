"""Source diagnostics for workflow mode check. No briefing, post or raw provider output."""
from datetime import datetime, timezone
import sources


def show(name, fn, expected=()):
    """Expose missing series even when the provider returned a partial success."""
    try:
        result = fn()
        data, errors = result if isinstance(result, tuple) else (result, [])
        missing = sorted(set(expected).difference(data)) if expected else []
        checked = {name: data}
        sources.validate_sources(checked, datetime.now(timezone.utc).date())  # the same check as in a run
        good = checked[name] or ()
        damaged = sorted(set(data).difference(good)) if expected else []
        detail = "%d entries" % len(good)
        if errors:
            detail += ", %d failed lookups" % len(errors)
        if missing:
            detail += ", missing " + ", ".join(missing)
        if damaged:
            detail += ", damaged " + ", ".join(damaged)
        elif checked.get("warnings"):
            detail += ", damaged rows removed"
        print(name, "partial" if errors or missing or checked.get("warnings") else "ok", detail)
    except Exception as error:
        # Never pass a request URL, provider response or exception body to the workflow log.
        print(name, "FAILED", type(error).__name__, getattr(error, "code", ""))


def calendar(now):
    events, parts = sources.official_calendar(now)
    return events, [name for name, state in parts.items() if not state.startswith("ok")]


def main():
    now = datetime.now(timezone.utc)
    show("calendar", lambda: calendar(now))
    show("world", lambda: sources.world(now.date()), sources.WORLD_SERIES)
    show("ecb", sources.ecb, ("EURUSD", "USDJPY", "GBPUSD", "USDCNY", "EA2Y", "EA10Y"))
    show("fiscal", sources.fiscal)
    show("central_banks", lambda: sources.central_banks(now))
    show("consensus", lambda: sources.consensus_calendar(now))
    show("kalshi_macro", sources.kalshi_macro)
    show("cot", sources.cot)
    show("auctions", lambda: sources.auctions(now))
    show("gdpnow", lambda: sources.gdpnow(now))
    show("eia", sources.eia)


if __name__ == "__main__":
    main()
