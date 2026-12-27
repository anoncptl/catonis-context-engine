"""Write a preview of the website and of the Discord post, made from synthetic data without any network access.

Usage: python make_preview.py [folder]      (default: preview)
"""
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from pipeline_case import NOW, Pipeline

BANNER = '<p class="notice">Preview with synthetic data. No figure or event on this page is real.</p>'


def main(target):
    target = Path(target)
    with tempfile.TemporaryDirectory() as folder:
        run = Pipeline(folder, env={'CONTEXT_ENGINE_PAGE_URL': 'https://example.invalid/context-engine/',
                                    'ALPHAVANTAGE_API_KEY': 'synthetic-av', 'EIA_API_KEY': 'synthetic-eia'})
        try:
            for now in (datetime(2026, 1, 8, 14, tzinfo=timezone.utc), datetime(2026, 1, 9, 14, tzinfo=timezone.utc), NOW):
                run.at(now).web.posted.clear()
                run.scheduled()
            pages = {str(p.relative_to(run.root / 'site')): p.read_text() for p in (run.root / 'site').rglob('*.html')}
            posts = list(run.web.posted)
        finally:
            run.close()
    for name, text in pages.items():
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        (target / name).write_text(text.replace('</header>', '</header>' + BANNER, 1))
    lines = ['# Sample Discord briefing', '', 'Synthetic data. Every block is one Discord message, exactly as it would be sent.', '']
    for n, post in enumerate(posts, 1):
        lines += ['## Message %d of %d (%d characters)' % (n, len(posts), len(post)), '', '```', post, '```', '']
    (target / 'discord_sample.md').write_text('\n'.join(lines))
    print('Wrote %d pages and %d Discord message(s) to %s' % (len(pages), len(posts), target))


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else 'preview')
