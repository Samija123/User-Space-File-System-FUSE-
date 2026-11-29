"""
visualize.py - turn a CS307 disk image into an HTML page you can open in any browser.

    python visualize.py disk.fsimg                 # writes disk_view.html and opens it
    python visualize.py disk.fsimg -o report.html --no-open

Shows: the layout, a map of every block (coloured by what it holds), the inodes,
and the directory tree. Read-only - the image is never changed.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import stat
import sys
import time
import webbrowser
from pathlib import Path

from disk import BLOCK_SIZE, DIRENT_SIZE, NO_BLOCK, ROOT_INO, Disk, unpack_dirent

MAX_CELLS = 16384      # block map is drawn for images up to 64 MiB


def _dir_entries(d: Disk, ino: int):
    n = d.read_inode(ino)
    out = []
    for i in range(n.num_blocks):
        blk = d.bmap(n, i)
        if not blk:
            continue
        data = d.read_block(blk)
        for off in range(0, BLOCK_SIZE, DIRENT_SIZE):
            if i * BLOCK_SIZE + off >= n.size:
                break
            child, name = unpack_dirent(data, off)
            if child:
                out.append((name, child))
    return out


def collect(d: Disk) -> dict:
    sb = d.sb
    # 1. names: walk the tree from "/"
    paths = {ROOT_INO: "/"}
    tree = []
    stack = [(ROOT_INO, "/", 0)]
    seen = set()
    while stack:
        ino, path, depth = stack.pop()
        if ino in seen:
            continue
        seen.add(ino)
        try:
            entries = _dir_entries(d, ino)
        except OSError:
            continue
        for name, child in sorted(entries, reverse=True):
            if name in (".", ".."):
                continue
            cpath = path.rstrip("/") + "/" + name
            paths.setdefault(child, cpath)
            try:
                is_dir = d.read_inode(child).is_dir
            except OSError:
                is_dir = False
            if is_dir:
                stack.append((child, cpath, depth + 1))
        tree.append((path, depth, [n for n, _ in entries]))

    # 2. block map: 0 free, 1 super, 2 ibitmap, 3 bbitmap, 4 itable, 5 data, 6 pointer, 7 leak
    kinds = [0] * sb.total_blocks
    owner = [0] * sb.total_blocks
    kinds[0] = 1
    for b in range(sb.inode_bitmap_start, sb.block_bitmap_start):
        kinds[b] = 2
    for b in range(sb.block_bitmap_start, sb.inode_table_start):
        kinds[b] = 3
    for b in range(sb.inode_table_start, sb.data_start):
        kinds[b] = 4

    inodes = []
    for ino in range(1, sb.total_inodes):
        if not d.is_inode_used(ino):
            continue
        n = d.read_inode(ino)
        ptr_blocks = set()
        if n.indirect:
            ptr_blocks.add(n.indirect)
        if n.double_indirect:
            ptr_blocks.add(n.double_indirect)
            ptr_blocks.update(b for b in d._read_ptrs(n.double_indirect) if b != NO_BLOCK)
        blocks = list(d.inode_blocks(n))
        for b in blocks:
            if 0 <= b < sb.total_blocks:
                kinds[b] = 6 if b in ptr_blocks else 5
                owner[b] = ino
        inodes.append({
            "ino": ino, "path": paths.get(ino, "(no name)"),
            "type": "dir" if n.is_dir else "file" if n.is_file else "other",
            "mode": stat.filemode(n.mode), "nlink": n.nlink, "size": n.size,
            "blocks": len(blocks), "ptr": len(ptr_blocks),
            "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(n.mtime)),
            "direct": [b for b in n.direct if b], "indirect": n.indirect,
            "double": n.double_indirect,
        })
    for b in range(sb.data_start, sb.total_blocks):
        if kinds[b] == 0 and d.is_block_used(b):
            kinds[b] = 7

    return {
        "image": os.path.abspath(d.path), "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sb": {
            "total_blocks": sb.total_blocks, "total_inodes": sb.total_inodes,
            "block_size": BLOCK_SIZE, "data_start": sb.data_start,
            "free_blocks": sb.free_blocks, "free_inodes": sb.free_inodes,
            "data_blocks": sb.data_blocks,
            "regions": [
                ["Superblock", 0, 0],
                ["Inode bitmap", sb.inode_bitmap_start, sb.block_bitmap_start - 1],
                ["Block bitmap", sb.block_bitmap_start, sb.inode_table_start - 1],
                ["Inode table", sb.inode_table_start, sb.data_start - 1],
                ["Data blocks", sb.data_start, sb.total_blocks - 1],
            ],
            "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sb.created)),
        },
        "kinds": kinds[:MAX_CELLS], "owner": owner[:MAX_CELLS],
        "truncated": sb.total_blocks > MAX_CELLS,
        "inodes": inodes, "tree": tree, "problems": d.check(),
    }


PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Disk image - __NAME__</title>
<style>
:root{--bg:#f6f5f1;--card:#fff;--ink:#1d1f24;--mute:#6b6f78;--line:#e3e1da;
--c1:#b4442f;--c2:#d98a2b;--c3:#c9a227;--c4:#5a6fb0;--c5:#2f8f6b;--c6:#8a5cb8;--c7:#e0453a;--c0:#ebe9e2}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:32px 20px 60px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:17px;margin:0 0 12px}
.sub{color:var(--mute);font-size:13px;word-break:break-all}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:22px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.card b{display:block;font-size:22px;font-variant-numeric:tabular-nums}.card span{color:var(--mute);font-size:13px}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 20px;margin-top:16px}
.ok{color:var(--c5);font-weight:600}.bad{color:var(--c7);font-weight:600}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mute);font-weight:600}td.n{font-variant-numeric:tabular-nums}
code{font:12.5px ui-monospace,Consolas,monospace}
.legend{display:flex;flex-wrap:wrap;gap:14px;font-size:13px;margin-bottom:12px}
.legend i{display:inline-block;width:12px;height:12px;border-radius:2px;margin-right:6px;vertical-align:-1px}
#map{display:grid;grid-template-columns:repeat(64,1fr);gap:1px;background:var(--line);border:1px solid var(--line)}
#map div{aspect-ratio:1;background:var(--c0)}#map div.hl{outline:2px solid var(--ink);outline-offset:-1px}
#tip{min-height:22px;font-size:13px;color:var(--mute);margin-top:8px}
.bar{display:flex;height:28px;border-radius:6px;overflow:hidden;margin:6px 0 10px}
.bar div{display:flex;align-items:center;justify-content:center;color:#fff;font-size:11.5px;white-space:nowrap;overflow:hidden}
.tree{font:13.5px ui-monospace,Consolas,monospace;line-height:1.7}
tr.sel{background:#f1efe8}tbody tr{cursor:pointer}
</style></head><body><main>
<h1>CS307 disk image</h1>
<div class="sub">__PATH__ &middot; created __CREATED__ &middot; report generated __GEN__</div>
<div class="cards" id="cards"></div>

<section><h2>Layout</h2><div class="bar" id="bar"></div><table id="regions"></table></section>

<section><h2>Block map</h2>
<div class="legend" id="legend"></div><div id="map"></div>
<div id="tip">Hover a block to see what it holds. Click an inode row below to highlight its blocks.</div></section>

<section><h2>Inodes in use</h2><table id="inodes"></table></section>
<section><h2>Directory tree</h2><div class="tree" id="tree"></div></section>
<section><h2>Consistency check</h2><div id="check"></div></section>
</main>
<script>
const D = __DATA__;
const S = D.sb, esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const KIND = ["Free","Superblock","Inode bitmap","Block bitmap","Inode table","File / dir data","Pointer block","Used but unowned"];
const COL = ["--c0","--c1","--c2","--c3","--c4","--c5","--c6","--c7"].map(v => `var(${v})`);
const fmt = n => n.toLocaleString("en-US");
const kb = b => b < 1024 ? b + " B" : b < 1048576 ? (b/1024).toFixed(1) + " KB" : (b/1048576).toFixed(2) + " MB";
const usedB = S.data_blocks - S.free_blocks, usedI = S.total_inodes - 1 - S.free_inodes;

document.getElementById("cards").innerHTML = [
  [kb(S.total_blocks * S.block_size), "image size"],
  [fmt(S.total_blocks), "blocks of " + kb(S.block_size)],
  [fmt(usedB) + " / " + fmt(S.data_blocks), "data blocks used (" + (100*usedB/S.data_blocks).toFixed(1) + "%)"],
  [fmt(usedI) + " / " + fmt(S.total_inodes - 1), "inodes used"],
].map(([v, l]) => `<div class="card"><b>${v}</b><span>${l}</span></div>`).join("");

const kindOfRegion = [1,2,3,4,5];
document.getElementById("bar").innerHTML = S.regions.map((r, i) => {
  const n = r[2] - r[1] + 1, w = Math.max(n / S.total_blocks * 100, i < 4 ? 4 : 0);
  return `<div style="flex:${w} 0 0;background:${COL[kindOfRegion[i]]}" title="${r[0]}">${i < 4 && w < 8 ? "" : r[0]}</div>`;
}).join("");
document.getElementById("regions").innerHTML = "<tr><th></th><th>Region</th><th>Blocks</th><th>Count</th></tr>" +
  S.regions.map((r, i) => `<tr><td><i style="display:inline-block;width:12px;height:12px;border-radius:2px;background:${COL[kindOfRegion[i]]}"></i></td>
  <td>${r[0]}</td><td class="n">${r[1]}${r[2] > r[1] ? " &ndash; " + r[2] : ""}</td><td class="n">${fmt(r[2]-r[1]+1)}</td></tr>`).join("");

document.getElementById("legend").innerHTML = KIND.map((k, i) =>
  (i === 7 && !D.kinds.includes(7)) ? "" : `<span><i style="background:${COL[i]}"></i>${k}</span>`).join("");
const byIno = {}; D.inodes.forEach(n => byIno[n.ino] = n);
const map = document.getElementById("map"), tip = document.getElementById("tip");
const frag = document.createDocumentFragment();
D.kinds.forEach((k, b) => { const c = document.createElement("div"); c.style.background = COL[k]; c.dataset.b = b; frag.appendChild(c); });
map.appendChild(frag);
map.addEventListener("mouseover", e => {
  const b = +e.target.dataset.b; if (isNaN(b)) return;
  const k = D.kinds[b], o = D.owner[b];
  tip.innerHTML = `Block <b>${b}</b> (byte offset ${fmt(b * S.block_size)}): ${KIND[k]}` +
    (o ? ` &middot; inode ${o} <code>${esc(byIno[o] ? byIno[o].path : "")}</code>` : "");
});
if (D.truncated) tip.insertAdjacentHTML("afterend", `<div class="sub">Only the first ${fmt(D.kinds.length)} blocks are drawn.</div>`);

const it = document.getElementById("inodes");
it.innerHTML = "<thead><tr><th>Inode</th><th>Path</th><th>Type</th><th>Mode</th><th>Links</th><th>Size</th><th>Blocks</th><th>Pointers</th><th>Modified</th></tr></thead><tbody>" +
  D.inodes.map(n => `<tr data-ino="${n.ino}"><td class="n">${n.ino}</td><td><code>${esc(n.path)}</code></td><td>${n.type}</td>
  <td><code>${n.mode}</code></td><td class="n">${n.nlink}</td><td class="n">${kb(n.size)}</td><td class="n">${n.blocks}</td>
  <td>${n.direct.length} direct${n.indirect ? ", indirect " + n.indirect : ""}${n.double ? ", double " + n.double : ""}</td>
  <td class="n">${n.mtime}</td></tr>`).join("") + "</tbody>";
it.addEventListener("click", e => {
  const tr = e.target.closest("tr[data-ino]"); if (!tr) return;
  const ino = +tr.dataset.ino, on = !tr.classList.contains("sel");
  it.querySelectorAll("tr.sel").forEach(r => r.classList.remove("sel"));
  map.querySelectorAll(".hl").forEach(c => c.classList.remove("hl"));
  if (on) { tr.classList.add("sel"); D.owner.forEach((o, b) => { if (o === ino) map.children[b].classList.add("hl"); }); }
});

document.getElementById("tree").innerHTML = D.tree.slice().sort((a, b) => a[0].localeCompare(b[0])).map(([p, depth, names]) =>
  `<div><b>${esc(p)}</b>${names.length ? "" : " <span class=sub>(empty)</span>"}</div>` +
  names.map(n => `<div style="padding-left:${18}px">${esc(n)}</div>`).join("")).join("");

document.getElementById("check").innerHTML = D.problems.length
  ? `<div class="bad">${D.problems.length} problem(s)</div><ul>${D.problems.map(p => `<li>${esc(p)}</li>`).join("")}</ul>`
  : `<div class="ok">OK - bitmaps, free counts and block ownership are all consistent.</div>`;
</script></body></html>
"""


def make_report(image: str, out: str) -> str:
    with Disk(image) as d:
        data = collect(d)
    page = (PAGE.replace("__NAME__", html.escape(os.path.basename(image)))
                .replace("__PATH__", html.escape(data["image"]))
                .replace("__CREATED__", data["sb"]["created"])
                .replace("__GEN__", data["generated"])
                .replace("__DATA__", json.dumps(data).replace("</", "<\\/")))
    with open(out, "w", encoding="utf-8") as f:
        f.write(page)
    return os.path.abspath(out)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Write an HTML view of a CS307 disk image.")
    p.add_argument("image")
    p.add_argument("-o", "--out", default="disk_view.html")
    p.add_argument("--no-open", action="store_true", help="don't open the browser")
    a = p.parse_args(argv)
    try:
        path = make_report(a.image, a.out)
    except (OSError, ValueError) as e:
        print("error:", e, file=sys.stderr)
        return 1
    print("Wrote", path)
    if not a.no_open:
        webbrowser.open(Path(path).as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
