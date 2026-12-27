# Catonis Context Engine

Catonis produces a daily global macro briefing with a dedicated Nasdaq-100 and NQ interpretation. The static site includes a calendar, market and policy tables, dated evidence, a briefing archive, source health and a graded Nasdaq-100 outlook. Saved records remain under `data/`. Each archive page resolves its own citations.

## Local verification

Use Python 3.12 with the IANA time zone database and Bash. The application uses the Python standard library. Run these commands from the repository root in an isolated checkout.

```bash
python3.12 -B -m unittest discover
python3.12 -B make_preview.py "$(mktemp -d)"
```

The preview uses synthetic services, a fixed clock and a mock Discord endpoint. Open [the sample site](preview/index.html) and [Discord sample](preview/discord_sample.md). Only `site/` belongs in the Pages artifact. To rebuild with saved briefs, use `python3.12 -B context_engine.py --site` in a disposable copy of the repository. This replaces local website files.

## Operation

GitHub Actions schedules `daily.yml` at 14:30 Europe/Vienna every Monday through Friday. DST changes are automatic. The job uses a GitHub-hosted runner. No local computer or external scheduler is required. The engine allows recovery through 16:59 Vienna time. A late start can miss the US open. The workflow uses the GitHub Pages environment and writes the generated site and persistent state back to the repository.

- `check` runs the source probe. Inspect its output for missing or partial feeds.
- `publish` rebuilds from saved records, commits changes and deploys Pages. It does not generate a briefing or send a digest.
- `scheduled` may generate a paid model request, save records, post to Discord and deploy. It can resume an unfinished daily publication during the window.
- `manual` requests another briefing and may send another digest even on a completed day.

For source coverage, key requirements and freshness rules, see [Data sources](docs/DATA_SOURCES.md). For staged deployment, failure recovery and rollback, see [Operations](docs/DEPLOYMENT.md). Keep all credentials in repository or environment secrets. An address or a noindex directive is not access control. Review site visibility and distribution rights before publishing.
