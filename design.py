"""
The shared look of every Catonis page: one stylesheet, one header and one page shell.

Black page, white type, figures in mono, and one light theme for daylight reading. No external files, fonts or
trackers, so a page works from GitHub Pages, from a local folder and offline. Section titles sit in a left column
on wide screens and above their content on phones.
"""
import html, re

CSS = """
[hidden]{display:none!important}
:root{--bg:#000;--fg:#f4f4f2;--mid:#b9b9b4;--dim:#8f8f8a;--line:#272725;--card:#0c0c0c;--down:#e8a3a0;--up:#a9d8b8;--base:#3a3a38;--warn:#e6cf98;
--sans:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;--mono:"IBM Plex Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color-scheme:dark}
html.paper{--bg:#faf9f5;--fg:#171511;--mid:#4d4940;--dim:#6a6559;--line:#ddd8cb;--card:#fff;--down:#a93226;--up:#2b6e43;--base:#cfc8b7;--warn:#80590c;color-scheme:light}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%;scroll-padding-top:56px}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.6 var(--sans)}
a{color:inherit;text-decoration-color:var(--dim);text-underline-offset:3px}a:hover{text-decoration-color:var(--fg)}
:focus-visible{outline:2px solid var(--mid);outline-offset:3px}
main{max-width:1060px;margin:0 auto;padding-block:26px 90px;padding-left:max(18px,env(safe-area-inset-left,0px));padding-right:max(18px,env(safe-area-inset-right,0px));overflow-wrap:anywhere}
p{margin:0}p+p{margin-top:10px}ul{margin:0;padding-left:18px}li{margin:4px 0}
h1{font-size:clamp(26px,4.4vw,40px);line-height:1.16;font-weight:600;letter-spacing:-.022em;margin:0;text-wrap:balance}
h2{font:500 12px/1.5 var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--dim);margin:0}
h3{font-size:18px;line-height:1.35;font-weight:600;letter-spacing:-.01em;margin:0}
h4{font:500 12px/1.5 var(--mono);color:var(--dim);margin:0 0 6px}
.site{display:flex;flex-wrap:wrap;gap:10px 24px;align-items:center;justify-content:space-between;padding-bottom:18px;border-bottom:1px solid var(--line)}
.brand{font-size:15px;text-decoration:none;color:var(--dim)}.brand b{color:var(--fg);font-weight:600;letter-spacing:.02em;margin-right:6px}
.site nav{display:flex;flex-wrap:wrap;gap:4px 18px;align-items:center;font-size:14px}.site nav a{text-decoration:none;color:var(--mid);padding:4px 0}
.site nav a:hover,.site nav a[aria-current]{color:var(--fg)}.site nav a[aria-current]{border-bottom:1px solid var(--fg)}
.theme{background:none;border:1px solid var(--line);border-radius:999px;color:var(--mid);font:inherit;font-size:13px;padding:4px 12px;cursor:pointer}.theme:hover{color:var(--fg);border-color:var(--mid)}
.toc{position:sticky;top:0;z-index:2;display:flex;gap:20px;overflow-x:auto;background:var(--bg);border-bottom:1px solid var(--line);font-size:13px;scrollbar-width:none}
.toc a{flex:none;text-decoration:none;color:var(--dim);padding:12px 0}.toc a:hover{color:var(--fg)}
.hero{padding:44px 0 38px;max-width:820px}.hero h1{margin:12px 0 16px}.kicker{font:500 12px/1.5 var(--mono);letter-spacing:.08em;color:var(--dim)}
.lead{font-size:18.5px;line-height:1.58}.mid{color:var(--mid)}.scope,.note{font-size:13.5px;line-height:1.55;color:var(--dim)}.scope{margin-top:16px}
.notice{border-left:2px solid var(--warn);padding:8px 0 8px 14px;margin:22px 0 0;font-size:14.5px;color:var(--mid)}
.row,.panel{border-top:1px solid var(--line);padding:30px 0}.panel>h2{margin-bottom:12px}
.brief-title{font:600 20px/1.3 var(--sans);letter-spacing:-.012em;text-transform:none;color:var(--fg)}
.body{min-width:0}.body>*+*{margin-top:18px}.body>.scope{margin-top:14px}
@media(min-width:860px){.row{display:grid;grid-template-columns:200px minmax(0,1fr);gap:0 36px}.row>h2{padding-top:3px}}
.dev{border-top:1px solid var(--line);padding-top:20px;margin-top:22px}.body>.dev:first-child{border-top:0;padding-top:0}
.dev p{margin-top:9px}.dev .k{color:var(--dim)}.dev .ev,.ev{font-size:13.5px;line-height:1.5;color:var(--dim)}
.tags{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}.tag{font-size:12.5px;line-height:1.4;color:var(--mid);border:1px solid var(--line);border-radius:999px;padding:2px 10px}
.tag.strong{color:var(--fg);border-color:var(--dim)}.tag.weak{color:var(--warn);border-color:var(--warn)}
dl{display:grid;grid-template-columns:150px minmax(0,1fr);gap:10px 20px;margin:0}dt{color:var(--dim);font-size:14.5px}dd{margin:0;min-width:0}
.boards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));gap:26px 36px}
.boards>div{min-width:0;overflow-x:auto}.boards table td{padding:7px 0}.boards td+td{padding-left:12px}.boards tr:last-child td{border-bottom:0}
td.v{font:500 14.5px/1.5 var(--mono);text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}td.c{font:13px/1.6 var(--mono);text-align:right;white-space:nowrap;color:var(--dim);font-variant-numeric:tabular-nums}
.old{color:var(--warn);font-size:12px;white-space:nowrap}
.driver{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));gap:22px 32px}.driver strong{display:block;font-size:17px;font-weight:600;margin:3px 0 5px}
table{width:100%;border-collapse:collapse;font-size:14.5px}th,td{text-align:left;padding:9px 14px 9px 0;border-bottom:1px solid var(--line);vertical-align:top}
th{font:500 12px/1.5 var(--mono);color:var(--dim)}td.n{font:13.5px/1.6 var(--mono);white-space:nowrap;font-variant-numeric:tabular-nums}.scroll{overflow-x:auto}
.muted{color:var(--dim)}.small{font-size:13.5px}.mono{font-family:var(--mono)}.big{font-size:22px;line-height:1.3;font-weight:600;margin:0 0 10px}
.ok{color:var(--up)}.fail{color:var(--down)}.warn{color:var(--warn)}
.meta{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0}.chip{font-size:13px;border:1px solid var(--line);border-radius:999px;padding:3px 11px;color:var(--mid)}.chip b{color:var(--fg);font-weight:500}.chip.bad{color:var(--down);border-color:var(--down)}
.grid{display:grid;gap:18px}@media(min-width:760px){.g2{grid-template-columns:repeat(2,minmax(0,1fr))}.g3{grid-template-columns:repeat(3,minmax(0,1fr))}}
details.more{border-top:1px solid var(--line);padding-top:12px}details.more summary{cursor:pointer;color:var(--mid);font-size:14.5px}details.more[open] summary{margin-bottom:10px;color:var(--fg)}
input[type=search]{width:100%;max-width:420px;background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:8px;font:inherit;padding:9px 12px;margin:0 0 14px}
.h{border:1px solid var(--line);border-radius:10px;background:var(--card);padding:16px}.h h3{font-size:16px}.h .cut{font-size:13px;color:var(--dim);margin:4px 0 12px}
.sc{border-top:1px solid var(--line);padding:10px 0}.sc .row{display:flex;border:0;padding:0;justify-content:space-between;gap:10px;font-size:13.5px;font-weight:600}
.bar{height:4px;background:var(--line);margin:6px 0 8px;position:relative}.bar i{position:absolute;inset:0 auto 0 0;background:var(--fg)}.bar u{position:absolute;top:-3px;width:2px;height:10px;background:var(--dim)}
.sc p{font-size:14px;margin:0 0 4px}.inv{color:var(--dim)}.flag{border-left:2px solid var(--warn);padding:4px 0 4px 10px;margin:6px 0;font-size:14px}
.chartbox{overflow-x:auto}.chartbox svg{display:block;width:100%;min-width:520px;height:auto}
.ch h2,.outlook h2{margin-bottom:12px}.ch .note,.outlook .note{margin-top:14px}.why{font-size:15px;margin-top:14px}
.ch .ln{fill:none;stroke:var(--fg);stroke-width:1.5;stroke-linejoin:round}.ch .ref{stroke:var(--line);stroke-width:1}
.ch .dash{stroke:var(--dim);stroke-width:1;stroke-dasharray:2 3}.ch .pt{fill:var(--mid)}.ch .now{fill:var(--fg);stroke:var(--bg);stroke-width:2}
.ch .zu{fill:var(--up);opacity:.8}.ch .zn{fill:var(--base)}.ch .zb{fill:var(--down);opacity:.8}
.ch .fb{fill:var(--down);opacity:.16}.ch .fu{fill:var(--up);opacity:.16}.ch .fn{fill:var(--base);opacity:.55}.ch .edge{fill:none;stroke:var(--dim);stroke-width:1;stroke-dasharray:3 4}.ch .tick{stroke:var(--line);stroke-width:1}
.ch .lb{fill:none;stroke:var(--down);stroke-width:1.2;opacity:.5}.ch .lu{fill:none;stroke:var(--up);stroke-width:1.2;opacity:.5}.ch .cu{fill:var(--up)}.ch .cb{fill:var(--down)}
.ch .lab{fill:var(--dim);font:400 10.5px var(--mono)}.ch .pu{fill:var(--up);font:500 11px var(--mono)}.ch .pn{fill:var(--mid);font:500 11px var(--mono)}.ch .pb{fill:var(--down);font:500 11px var(--mono)}
.hz{border-top:1px solid var(--line)}.hz:last-of-type{border-bottom:1px solid var(--line)}.hz>p{padding:12px 0;margin:0}
.hz summary{list-style:none;cursor:pointer;display:grid;grid-template-columns:120px 1fr;grid-template-areas:"hl strip" ". hist" ". cuts";column-gap:18px;padding:18px 0 14px}
.hz summary::-webkit-details-marker{display:none}
.hl{grid-area:hl;font-size:15px;font-weight:500;align-self:center}.hl::after{content:"+";color:var(--dim);font:400 13px var(--mono);margin-left:8px}.hz[open] .hl::after{content:"\\2212"}
.strip,.hist{display:flex;gap:2px}.strip{grid-area:strip;height:22px}
.strip i{font:500 11px/22px var(--mono);color:#000;text-align:center;min-width:0;overflow:hidden;font-variant-numeric:tabular-nums}
.hist{grid-area:hist;height:2px;margin-top:5px;opacity:.55}
.b{--c:var(--down)}.n{--c:var(--base)}.u{--c:var(--up)}.strip i,.hist i{background:var(--c)}.strip i.n{color:var(--fg)}html.paper .strip i{color:#fff}html.paper .strip i.n{color:var(--fg)}
.cuts{grid-area:cuts;position:relative;height:16px;margin-top:4px}.cuts em{position:absolute;transform:translateX(-50%);font:400 11px var(--mono);color:var(--dim);white-space:nowrap}
.if{list-style:none;margin:0;padding:0 0 18px 138px;display:grid;gap:12px}.if li{border-left:2px solid var(--c);padding-left:12px;margin:0}.if p{font-size:14.5px}.if small{display:block;font-size:13px;color:var(--dim);margin-top:2px}
footer{border-top:1px solid var(--line);padding-top:18px;margin-top:10px;font-size:13px;color:var(--dim);display:grid;gap:6px}
@media(max-width:600px){body{font-size:15.5px}.hero{padding:30px 0 28px}.lead{font-size:17px}dl{grid-template-columns:1fr;gap:2px}dd{margin-bottom:12px}
.stack td[data-label]::before{content:attr(data-label) " ";color:var(--dim)}.stack thead{display:none}.stack tr{display:block;border-bottom:1px solid var(--line);padding:10px 0}.stack td{display:block;border:0;padding:1px 0;white-space:normal}
.hz summary{grid-template-columns:1fr;grid-template-areas:"hl" "strip" "hist" "cuts";row-gap:8px}.hist{margin-top:0}.if{padding-left:0}}
@media print{.toc,.theme,.site nav{display:none}:root,html.paper{--bg:#fff;--fg:#000;--mid:#333;--dim:#555;--line:#ccc}}
"""

SCRIPT = ('(function(){var r=document.documentElement,b=document.querySelector(".theme");'
          'function mark(){b.textContent=r.classList.contains("paper")?"Dark":"Light"}'
          'if(b){mark();b.onclick=function(){var p=r.classList.toggle("paper");try{localStorage.setItem("ce-theme",p?"paper":"minimal")}catch(e){}mark()}}'
          'var q=document.getElementById("filter");if(q)q.oninput=function(){var s=q.value.toLowerCase();'
          'document.querySelectorAll("tr[data-t]").forEach(function(t){t.hidden=t.dataset.t.indexOf(s)<0})}})()')

PAGES = (("latest", "index.html", "Latest"), ("record", "record.html", "Track record"),
         ("archive", "archive.html", "Archive"), ("sources", "sources.html", "Sources"))


def e(x):
    # JSON may contain isolated UTF-16 surrogates. Keep valid Unicode and replace
    # only those unencodable code points in the rendered copy.
    return html.escape(re.sub(r"[\ud800-\udfff]", "\ufffd", "" if x is None else str(x)))


def header(active="", prefix=""):
    """Brand, page navigation and theme switch. The prefix must already be a checked relative path."""
    links = "".join('<a href="%s%s"%s>%s</a>' % (e(prefix), href, ' aria-current="page"' if key == active else "", label)
                    for key, href, label in PAGES)
    return ('<header class="site"><a class="brand" href="%sindex.html"><b>Catonis</b>Context Engine</a><nav aria-label="Pages">%s'
            '<button class="theme" type="button" aria-label="Switch between dark and light">Light</button></nav></header>') % (e(prefix), links)


def row(title, body, anchor="", heading=""):
    """A section with its title in the left column. An empty body gives no section."""
    if not body:
        return ""
    return '<section class="row"%s><h2%s>%s</h2><div class="body">%s</div></section>' % (
        ' id="%s"' % anchor if anchor else "", ' class="%s"' % heading if heading else "", title, body)


def shell(title, body):
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="robots" content="noindex">'
            '<title>%s</title><style>%s</style>'
            '<script>try{if(localStorage.getItem("ce-theme")==="paper")document.documentElement.classList.add("paper")}catch(e){}</script>'
            '</head><body><main>%s</main><script>%s</script></body></html>') % (e(title), CSS, body, SCRIPT)
