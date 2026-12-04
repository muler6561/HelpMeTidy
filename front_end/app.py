"""Help Me Tidy 前端（Gradio 6）：對話式介面。
執行：TIDY_API_BASE=http://127.0.0.1:8000/api/v1 python app.py
"""
import hashlib
import html
import json
import math
import os
import random
import re
import shutil
import time
from datetime import datetime, timedelta, timezone

import gradio as gr
from PIL import Image

from api_client import BASE, ApiError, call, get_binary

AVAIL = {"available": "可用", "unavailable": "不可用", "unknown": "未知"}
AVAIL_CH = list(AVAIL.values())
AVAIL_REV = {v: k for k, v in AVAIL.items()}
FIT = {"confirmed": "✅ 已確認放得下", "unknown": "⚠️ 容量未知"}
DIMS = [("width_cm", "寬"), ("depth_cm", "深"), ("height_cm", "高")]
NOT_ROOM_CODES = {"NOT_ROOM_IMAGE", "INVALID_IMAGE_CONTENT"}
CACHE_DIR = os.path.abspath(os.getenv("TIDY_CACHE_DIR", ".tidy_cache"))  # 本機照片備份，供還原對話時顯示
EXT = {"image/jpeg": ".jpg", "image/png": ".png"}

NOT_ROOM_MSG = ("🤔 這張照片看起來不是房間或收納空間，我沒辦法從中辨識出可以整理的區域。\n\n"
                "請改傳**能看到家具與收納處**的房間照片（例如書桌、書架、抽屜、衣櫃），"
                "盡量拍到整面、光線充足。")

HEAD = """
<style>@media (min-width: 900px) {html, body {height: 100vh !important; overflow: hidden !important;}}</style>
<meta name="google" content="notranslate">
<script>
document.documentElement.lang = "zh-TW";
document.documentElement.setAttribute("translate", "no");
document.addEventListener("contextmenu", function (e) {
  if (!e.target.closest("input,textarea,[contenteditable]")) e.preventDefault();
}, true);
(function () {
  function tab(name) {
    return function () {
      var t = Array.prototype.slice.call(document.querySelectorAll('button[role="tab"]'));
      return t.filter(function (b) { return b.textContent.trim() === name && b.offsetWidth > 0; })[0];
    };
  }
  function btnText(t) {
    return Array.prototype.slice.call(document.querySelectorAll('button')).filter(function (b) { return b.textContent.trim() === t; })[0];
  }
  var STEPS = [
    {find: function () { return document.querySelector('#mm-box'); }, title: '① 輸入文字',
     text: '用一兩句話說明想怎麼整理，例如：「課本要放順手的地方，抽屜不要塞太滿」。'},
    {find: function () { return document.querySelector('#mm-box .upload-button'); }, title: '② 加入照片',
     text: '按迴紋針上傳 1–5 張房間照片（要拍到書桌、書架、抽屜等收納空間），再按 Enter 送出。'},
    {find: tab('房間資料'), title: '③ 補充房間資料（選填）',
     text: '填房間尺寸、不可移動的家具等，AI 會一起參考。'},
    {find: tab('辨識結果'), title: '④ 檢查辨識結果',
     text: 'AI 看到的物品與收納區域。看錯的直接改，也可以標記哪些物品「常用」，沒問題就按「確認辨識並產生計畫」。'},
    {find: tab('待辦清單'), title: '⑤ 照清單整理',
     text: '整理完一項就勾選，可以跳著勾；沒勾的項目會列出來提醒你。'},
    {find: tab('物品位置'), title: '⑥ 查詢與管理物品',
     text: '輸入物品名稱查位置，也能修改名稱、更新物品放在哪裡。'},
    {find: function () { return btnText('＋ 新對話'); }, title: '⑦ 對話紀錄',
     text: '左側會保存你的對話，點選就能回到先前的整理；「＋ 新對話」可重新開始。'},
    {find: function () { return document.querySelector('#help-btn'); }, title: '想再看一次？',
     text: '隨時按右下角的「?」重看這份教學。'}
  ];
  var idx = 0, spot = null, card = null;
  function get(i) { var e = STEPS[i].find(); return e && e.offsetWidth > 0 ? e : null; }
  function clear() {
    if (spot) spot.remove();
    if (card) card.remove();
    spot = card = null;
    window.removeEventListener('resize', place);
    window.removeEventListener('keydown', onKey);
  }
  function finish() {
    clear();
    try { localStorage.setItem('tidyTourDone', '1'); } catch (e) {}
  }
  function onKey(e) { if (e.key === 'Escape') finish(); }
  function place() {
    if (!card) return;
    var el = get(idx);
    if (!el) { next(1); return; }
    var r = el.getBoundingClientRect(), pad = 6;
    spot.style.cssText = 'left:' + (r.left - pad) + 'px;top:' + (r.top - pad) + 'px;width:' +
      (r.width + pad * 2) + 'px;height:' + (r.height + pad * 2) + 'px;';
    var cw = card.offsetWidth, ch = card.offsetHeight;
    var below = r.bottom + ch + 24 < window.innerHeight;
    var top = below ? r.bottom + 16 : Math.max(12, r.top - ch - 16);
    var left = Math.min(Math.max(12, r.left + r.width / 2 - cw / 2), window.innerWidth - cw - 12);
    card.style.top = top + 'px';
    card.style.left = left + 'px';
  }
  function next(d) {
    idx += d;
    while (idx >= 0 && idx < STEPS.length && !get(idx)) idx += (d || 1);
    if (idx >= STEPS.length || idx < 0) { finish(); return; }
    render();
  }
  function render() {
    var s = STEPS[idx];
    card.innerHTML = '<div class="tt-step">' + (idx + 1) + ' / ' + STEPS.length + '</div>' +
      '<div class="tt-title">' + s.title + '</div><div class="tt-text">' + s.text + '</div>' +
      '<div class="tt-actions"><button class="tt-skip">略過</button><span style="flex:1"></span>' +
      (idx > 0 ? '<button class="tt-prev">上一步</button>' : '') +
      '<button class="tt-next">' + (idx === STEPS.length - 1 ? '完成' : '下一步') + '</button></div>';
    card.querySelector('.tt-skip').onclick = finish;
    card.querySelector('.tt-next').onclick = function () { idx === STEPS.length - 1 ? finish() : next(1); };
    var p = card.querySelector('.tt-prev');
    if (p) p.onclick = function () { next(-1); };
    place();
  }
  window.tidyTour = function () {
    clear();
    idx = 0;
    spot = document.createElement('div'); spot.className = 'tt-spot';
    card = document.createElement('div'); card.className = 'tt-card';
    document.body.appendChild(spot); document.body.appendChild(card);
    window.addEventListener('resize', place);
    window.addEventListener('keydown', onKey);
    if (!get(0)) { next(1); } else { render(); }
  };
})();
</script>
"""

CSS = """
:root {--bg:#faf9f5; --ink:#2b2a27; --muted:#7a766d; --accent:#c96442; --line:#e8e5dc;
       --card:#ffffff; --field:#f4f2ec; --side:#f3f1ea; --cur:#ece9df; --shadow:rgba(60,50,30,.07);}
/*DARK*/
body, .gradio-container {background: var(--bg) !important; color: var(--ink);}
html, body, gradio-app {background: var(--bg) !important;}
.gradio-container {max-width: none !important; width: 100% !important; padding: 0 24px !important;}
.gradio-container .main, .gradio-container .contain {max-width: none !important;}
/* 對話區：輸入框固定在底部、不跟著附件預覽跑位；外層一律透明，去掉方形色塊 */
#chat-col, #chat-col > .form, #chat-col .form, #chat-col .block, #chat-col .wrapper, #chat-col .full-container {
  background: transparent !important; border: none !important; box-shadow: none !important;}
#chat-col .form {padding: 0 !important;}
#mm-box {position: relative !important; inset: auto !important; transform: none !important; flex: none !important;
         border-radius: 26px !important; border: 1px solid var(--line) !important; background: var(--card) !important;
         box-shadow: 0 2px 18px var(--shadow) !important; color: var(--ink) !important;}
#mm-box::before {content: ""; position: absolute; left: 12px; right: 12px; top: -30px; height: 30px; pointer-events: none;
                 background: linear-gradient(to bottom, transparent, var(--bg));}
#mm-box textarea, #mm-box .full-container, #mm-box .upload-button {background: transparent !important; color: var(--ink) !important;}
#mm-box textarea {padding-left: 16px !important; padding-right: 14px !important;}
#mm-box .thumbnails {padding-left: 12px !important;}
#input-col {background: transparent !important; border: none !important; box-shadow: none !important; padding: 0 !important; gap: 8px !important;}
#quick-row {background: transparent !important; border: none !important; flex-wrap: wrap !important; gap: 8px !important; padding: 0 6px !important;}
#quick-row .qbtn {flex: 0 0 auto !important; width: auto !important; min-width: 0 !important; max-width: 100% !important; border-radius: 999px !important;
                  background: var(--card) !important; color: var(--ink) !important; border: 1px solid var(--line) !important; font-size: .9rem;}
#quick-row .qbtn:hover {background: var(--cur) !important;}
#mm-box .thumbnails, #mm-box .thumbnail-item {position: static !important;}
.hist-row {gap: 4px !important; flex-wrap: nowrap !important;}
.hist-row button {text-align: left; justify-content: flex-start; overflow: hidden; white-space: nowrap; text-overflow: ellipsis;}
.hist-cur {background: var(--cur) !important; font-weight: 600;}
footer {display: none !important;}
#hdr h1 {font-weight: 500; font-size: 1.45rem; margin: 6px 0 0;}
#chat, #chat .bubble-wrap, #chat .wrapper, #chat .message-wrap {border: none !important; background: transparent !important; box-shadow: none !important;}
#chat .bot, #chat .message.bot {background: var(--card) !important; color: var(--ink) !important; border-color: var(--line) !important;}
#chat .user, #chat .message.user {color: var(--ink) !important;}
#chat .placeholder-content, #chat .placeholder {text-align: center;}
#panel {background: var(--card); border: 1px solid var(--line); border-radius: 22px; padding: 10px 18px 18px;}
#panel button[role="tab"] {font-weight: 500;}
#panel {padding-bottom: 24px !important;}
#panel > * {flex-shrink: 0 !important;}
#panel .tabs, #panel .tabitem {overflow: visible !important; height: auto !important; max-height: none !important;}
#confirm-btn {position: sticky; bottom: 12px; z-index: 5; margin-top: 12px; box-shadow: 0 4px 14px var(--shadow);}
#panel .block, #panel .form {background: transparent !important;}
#panel input:not([type=checkbox]):not([type=radio]), #panel textarea, #panel select, #panel .wrap-inner, #panel ul.options {background: var(--field) !important; color: var(--ink) !important;}
#panel ul.options li {color: var(--ink) !important;}
#panel ul.options li:hover, #panel ul.options li.selected {background: var(--cur) !important;}
#panel label span, #panel .prose, #panel .prose * {color: var(--ink);}
#panel table, #panel th, #panel td {border-color: var(--line) !important; background: transparent !important; color: var(--ink) !important;}
#panel th {background: var(--field) !important;}
#panel td, #panel th {word-break: keep-all; overflow-wrap: anywhere; min-width: 3.2em;}
#todo .wrap {display: flex; flex-direction: column; gap: 8px;}
#todo label {width: 100%; background: var(--field); border: 1px solid var(--line); border-radius: 12px; padding: 12px 14px; color: var(--ink);}
/* 修改欄位時不要閃出「queue 0.1s」進度遮罩 */
#panel .wrap.default, #panel .wrap.translucent, #panel .progress-text, #panel .eta-bar {display: none !important;}
#panel .pending, #panel .generating {opacity: 1 !important;}
#help-btn {position: fixed; right: 26px; bottom: 26px; z-index: 50; width: 44px !important; min-width: 44px !important;
           height: 44px; border-radius: 50% !important; padding: 0 !important; font-size: 1.1rem;
           background: var(--card) !important; color: var(--accent) !important; border: 1px solid var(--line) !important;
           box-shadow: 0 2px 12px rgba(0,0,0,.12);}
.tt-spot {position: fixed; z-index: 9998; border: 3px solid #c96442; border-radius: 16px; pointer-events: none;
          box-shadow: 0 0 0 9999px rgba(30,28,24,.55); transition: all .2s;}
.tt-card {position: fixed; z-index: 9999; width: 320px; background: var(--card); border-radius: 16px; padding: 16px 18px;
          box-shadow: 0 8px 32px rgba(0,0,0,.28); font-size: 14px; line-height: 1.55; color: var(--ink);}
.tt-step {font-size: 12px; color: var(--muted); margin-bottom: 2px;}
.tt-title {font-size: 16px; font-weight: 600; margin-bottom: 6px;}
.tt-actions {display: flex; gap: 8px; margin-top: 14px; align-items: center;}
.tt-card button {border: 1px solid var(--line); background: var(--card); color: var(--ink); border-radius: 10px; padding: 6px 14px; cursor: pointer;}
.tt-card .tt-next {background: #c96442; color: #fff; border-color: #c96442;}
.tt-card .tt-skip {border: none; color: var(--muted);}
@media (min-width: 900px) {
  .gradio-container {height: 100vh !important; overflow: hidden !important;}
  #main-row {display: grid !important; grid-template-columns: minmax(0, 6fr) minmax(0, 5fr); gap: 16px;
             grid-template-rows: minmax(0, 1fr); height: calc(100vh - 32px); flex-wrap: nowrap !important; align-items: stretch;}
  #chat-col {display: grid !important; grid-template-rows: minmax(0, 1fr) auto; gap: 12px; height: 100%;
             min-width: 0 !important; max-width: none !important;}
  #chat {height: 100% !important; min-height: 0 !important;}
  #panel {height: 100%; overflow-y: auto; min-width: 0 !important; max-width: none !important;}
}
/* 辨識結果每列太窄時換行，不要出現水平捲軸 */
#panel .row {flex-wrap: wrap !important; overflow-x: hidden !important;}
#panel .row > * {min-width: 110px !important;}
#panel .row > .rm-btn {min-width: 84px !important; flex: 0 0 auto !important;}
"""
DARK_VARS = """--bg:#1a1a1a; --ink:#ececec; --muted:#9e9e9e; --line:#333333; --card:#242424; --field:#2c2c2c;
  --side:#141414; --cur:#2f2f2f; --shadow:rgba(0,0,0,.45); color-scheme: dark;"""
CSS = CSS.replace("/*DARK*/", "@media (prefers-color-scheme: dark) {:root {" + DARK_VARS + "}}\n"
                  ".dark, .dark body, .dark .gradio-container {" + DARK_VARS + "}\n"
                  ".dark .sidebar, .dark [class*='sidebar'] {background: var(--side) !important;}\n"
                  "@media (prefers-color-scheme: dark) {.sidebar, [class*='sidebar'] {background: var(--side) !important;}}")


# 動態欄位被重繪前，先讓目前聚焦的欄位失焦，避免瀏覽器對已移除的欄位送出事件
BLUR_JS = "() => { if (document.activeElement) document.activeElement.blur(); }"


class Notice(Exception):
    """需使用者先處理的提示（不呼叫 API）。drop_files=True 時，送回輸入框前移除有問題的照片。"""

    def __init__(self, msg, drop_files=False):
        super().__init__(msg)
        self.drop_files = drop_files


def esc(t):
    return html.escape(str(t if t is not None else "")).replace("|", "\\|").replace("\n", " ")


def blank(v):
    return v is None or str(v).strip() == ""


def new_state():
    return {"sid": None, "revision": None, "scene": None, "scene_confirmed": False, "plan": None,
            "plan_started": False, "image_ids": [], "uploaded_key": None, "requirement": "",
            "pending": {}, "chat": [], "locations": {}, "ver": random.randint(0, 10**9),
            "history": [], "usage": {}, "title": "", "qs": [], "tmp": 0, "quick": []}


def say(S, role, content):
    S["chat"].append({"role": role, "content": content})


# ---------- 查找與格式 ----------
def find(S, kind, _id):
    key = "items" if kind == "item" else "regions"
    return next((x for x in (S["scene"] or {}).get(key, []) if x[kind + "_id"] == _id), None)


def names(S):
    d = {}
    for kind in ("item", "region"):
        for x in (S["scene"] or {}).get(kind + "s", []):
            d[x[kind + "_id"]] = x.get("name") or x[kind + "_id"]
    return lambda i: esc(d.get(i, i))


MANUAL = "使用者手動新增"  # 手動新增物品的備註；ID 以 new: 開頭，由後端確認時配發正式 ID


def tmp_id(S, kind):
    S["tmp"] = S.get("tmp", 0) + 1
    return f"new:{kind}_{S['tmp']}"


def uniq_name(S, kind, base):
    key = "items" if kind == "item" else "regions"
    used = {x["name"] for x in S["scene"][key]}
    n = 1
    while f"{base}{n}" in used:
        n += 1
    return f"{base}{n}"


def drop_entity(S, kind, _id):
    """刪除辨識結果中的物品／區域，並一併清掉指向它的空間關係、觀察位置與相關問題。"""
    sc, key = S["scene"], ("items" if kind == "item" else "regions")
    sc[key] = [x for x in sc[key] if x[kind + "_id"] != _id]
    sc["relations"] = [r for r in sc.get("relations") or [] if r.get(kind + "_id") != _id]
    if kind == "region":
        for it in sc["items"]:
            if it.get("observed_region_id") == _id:
                it["observed_region_id"] = None
    qs = []
    for q in sc.get("questions") or []:
        ids = q.get("related_ids") or []
        new = [i for i in ids if i != _id]
        if ids and not new:
            continue
        qs.append({**q, "related_ids": new})
    sc["questions"] = qs
    S["usage"].pop(_id, None)


# ---------- 回覆選項按鈕（不必打特定句型）----------
QN = 6
YESNO = re.compile(r"是否|有沒有|有無|能否|可否|嗎|放得下|有空間")
OPEN_Q = re.compile(r"哪(個|些|裡|邊)|替代|其他區域|改放")


def make_quick(S):
    """依目前狀態產生輸入框上方的選項：[{label, text, kind}]，kind=confirm 代表直接執行「確認辨識」。"""
    sc = S.get("scene")
    if not S.get("sid") or not sc:
        return []
    if not S["scene_confirmed"]:
        return [{"label": "✅ 確認辨識並產生計畫", "text": "", "kind": "confirm"}]
    items = {i["item_id"]: i["name"] for i in sc["items"]}
    regs = {r["region_id"]: r for r in sc["regions"]}
    out = []

    def add(label, text=None):
        text = label if text is None else text
        if len(out) < QN and not any(o["text"] == text for o in out):
            out.append({"label": label, "text": text, "kind": "text"})

    qs = S.get("qs") or []
    if qs:
        if S.get("await_clarify"):
            add("👍 沒問題，照目前設定", "沒問題")
        before = len(out)
        for q in qs:
            for i in q.get("related_ids") or []:
                if i in regs:
                    add(f"{regs[i]['name']}可以用")
                    add(f"{regs[i]['name']}不能用")
                elif i in items and S.get("await_clarify"):
                    add(f"{items[i]}每天用")
                    add(f"{items[i]}很少用")
        if len(out) == before and len(qs) == 1 and not S.get("await_clarify"):
            t = qs[0]["text"]
            if OPEN_Q.search(t):
                for r in regs.values():
                    if r["availability"] != "unavailable":
                        add(f"{r['name']}可以用")
            elif YESNO.search(t):
                add("是的")
                add("不是")
                add("不確定")
        return out
    steps = (S.get("plan") or {}).get("steps", [])
    for st in [x for x in steps if x["status"] != "completed"][:3]:
        iid, tr = (st.get("item_ids") or [None])[0], st.get("target_region_id")
        if iid in items and tr in regs:
            add(f"↩ {items[iid]}放不下", f"{regs[tr]['name']}放不下{items[iid]}")
    for name in list(items.values())[:3]:
        add(f"📍 {name}在哪裡？", f"{name}在哪裡？")
    return out


def quick_updates(S):
    opts = S["quick"] = make_quick(S)
    return [gr.update(visible=bool(opts))] + [
        gr.update(value=opts[i]["label"], visible=True) if i < len(opts) else gr.update(visible=False)
        for i in range(QN)]


TW = timezone(timedelta(hours=8))  # 台灣時間 UTC+8（無日光節約）


def fmt_time(t):
    """一律顯示台灣時間；後端若回傳不含時區的時間，視為 UTC。"""
    try:
        d = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
    except ValueError:
        return str(t)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(TW).strftime("%m/%d %H:%M")


def fmt(v):
    return "" if v is None else f"{v:g}"


def parse_num(text, label, prev, maxv):
    """即時檢查數字。回傳 (新值, 提醒)；新值 None 代表留白。"""
    s = str(text if text is not None else "").strip().replace(",", "")
    if s == "":
        return None, None
    try:
        v = float(s)
    except ValueError:
        return prev, f"{label}「{s}」不是數字，已還原。請輸入阿拉伯數字，例如 40。"
    if math.isnan(v) or math.isinf(v):
        return prev, f"{label}不是有效數字，已還原。"
    msg = None
    if v < 0:
        v, msg = abs(v), f"{label}不能是負數，已改成 {abs(v):g}。"
    if v == 0:
        return prev, f"{label}必須大於 0，已還原。"
    if v > maxv:
        return prev, f"{label} {v:g} 超出合理範圍（上限 {maxv:g}），已還原。"
    return round(v, 1), msg


def check_name(S, kind, _id, text):
    """名稱即時檢查，回傳 (名稱, 提醒)。"""
    s = (text or "").strip()
    obj = find(S, kind, _id)
    if obj is None:  # 該列剛被刪除
        return s, None
    cur = obj["name"]
    if not s:
        return cur, "名稱不能空白，已還原。"
    if len(s) > 30:
        return cur, "名稱太長（上限 30 字），已還原。"
    key = "items" if kind == "item" else "regions"
    if any(x["name"] == s and x[kind + "_id"] != _id for x in S["scene"][key]):
        return cur, f"已經有叫「{s}」的項目，請換個名稱，已還原。"
    return s, None


# ---------- 右側面板文字 ----------
def plan_info_md(S):
    p = S["plan"]
    if not p:
        return "_尚無計畫。確認辨識結果後，AI 會產生整理步驟。_"
    out = [f"**計畫 v{p['plan_version']}**　{esc(p.get('change_reason'))}"]
    if p.get("pending_confirmations"):
        out += ["", "**待確認**"] + [f"- {esc(c)}" for c in p["pending_confirmations"]]
    return "\n".join(out)


def zh_reason(t):
    return str(t or "").replace("daily", "每天用").replace("rarely", "很少用")


def plan_table_md(S):
    p = S["plan"]
    if not p:
        return ""
    n = names(S)
    out = ["| 物品 | 放到 | 理由 | 容量 |", "|---|---|---|---|"]
    for a in p["assignments"]:
        out.append(f"| {n(a['item_id'])} | {n(a['region_id'])} | {esc(zh_reason(a.get('reason')))} | "
                   f"{FIT.get(a.get('fit_status'), esc(a.get('fit_status')))} |")
    return "\n".join(out)


def remind_md(S, selected):
    steps = (S["plan"] or {}).get("steps", [])
    if not steps:
        return ""
    sel = set(selected or [])
    left = [(i, s) for i, s in enumerate(steps, 1) if s["step_id"] not in sel and s["status"] != "completed"]
    unsent = [s for s in steps if s["step_id"] in sel and s["status"] != "completed"]
    out = []
    if unsent:
        out.append(f"📝 已勾 {len(unsent)} 項，**按下方按鈕才會記錄**。")
    if left:
        out.append(f"⏳ **還有 {len(left)} 項沒勾：**\n" + "\n".join(f"- {i}. {esc(s['instruction'])}" for i, s in left))
    elif not unsent:
        out.append("🎉 全部步驟都完成了！")
    return "\n\n".join(out)


def meta_md(S):
    return ""


def render(S):
    steps = (S["plan"] or {}).get("steps", [])
    choices = [(f"{i}. {s['instruction']}", s["step_id"]) for i, s in enumerate(steps, 1)]
    done = [s["step_id"] for s in steps if s["status"] == "completed"]
    return (plan_info_md(S), gr.update(choices=choices, value=done), remind_md(S, done),
            plan_table_md(S), meta_md(S), str(S["ver"]))


def scene_md(S):
    sc = S["scene"]
    out = ["我看完照片了：", "", "**收納區域**　" + "、".join(esc(r["name"]) for r in sc["regions"]), "",
           "**物品**　" + "、".join(esc(i["name"]) + ("❓" if i["needs_confirmation"] else "") for i in sc["items"])]
    if sc.get("questions"):
        out += ["", "**想請你確認**"] + [f"- {esc(q['text'])}" for q in sc["questions"]]
    out += ["", "👉 請到右側「辨識結果」檢查（可新增或刪除辨識錯的項目），沒問題就按「確認辨識並產生計畫」，或直接按輸入框上方的按鈕。"]
    return "\n".join(out)


# ---------- 錯誤處理 ----------
def explain(S, e):
    if e.code in NOT_ROOM_CODES:
        S["uploaded_key"] = None
        return NOT_ROOM_MSG
    if e.code == "REVISION_CONFLICT":
        try:
            reload_session(S)
        except ApiError:
            pass
        return "⚠️ 資料已有更新，已重新載入最新狀態。請確認後再重新操作（你的輸入已保留）。"
    if e.code == "NETWORK":
        return "⚠️ 連線逾時，**操作不一定失敗**。請再按一次，系統會沿用原請求取回結果，不會重複執行。"
    if e.code == "REQUEST_IN_PROGRESS":
        return "⏳ 上一次操作仍在處理中，請稍候再試一次。"
    if e.http in (429, 503):
        w = f"約 {e.retry_after} 秒" if e.retry_after else "一小段時間"
        return f"⚠️ 服務忙碌或暫時無法使用（{esc(e.code)}）。請等待{w}後再試（會沿用原請求）。"
    if e.http == 404:
        return f"⚠️ 找不到資源（{esc(e.code)}）：{esc(e.message)}"
    if e.http in (413, 415):
        return f"⚠️ 圖片無法使用（{esc(e.code)}）：{esc(e.message)}請重新選擇 1–5 張 10 MiB 以內的 JPEG／PNG。"
    if e.code in ("INVALID_SCENE", "INVALID_REFERENCE", "INVALID_REQUEST"):
        m = e.message or ""
        if "未知可用狀態" in m:
            return "⚠️ 有區域的可用狀態還是「未知」。請到「辨識結果」把它改成「可用」或「不可用」，再勾「已確認」。"
        if "必須有相關問題" in m:
            return "⚠️ 有項目被取消了「已確認」。請把辨識結果裡所有項目都勾選為「已確認」後再送出。"
        return f"⚠️ 辨識資料有問題，請回「辨識結果」檢查標紅字的項目。（{esc(m)}）"
    if e.code == "IDEMPOTENCY_CONFLICT":
        return "⚠️ 請求識別碼衝突（前端邏輯錯誤），請重新整理頁面。"
    return f"⚠️ {esc(e.code)}：{esc(e.message)}"


def grammar_hint(S):
    sc = S["scene"] or {}
    its = [esc(i["name"]) for i in sc.get("items", [])]
    rgs = [esc(r["name"]) for r in sc.get("regions", [])]
    a = its[0] if its else "物品"
    r1 = rgs[0] if rgs else "區域"
    return (f"\n\n💡 用自己的話說就好，名稱簡寫我會幫你對應（例如「{a}不要放{r1}」、「{a}每天用」）。"
            "如果沒有特別要求，回「沒問題」就會照你勾選的「常用」繼續。\n\n"
            f"目前的物品：{'、'.join(its)}\n\n目前的區域：{'、'.join(rgs)}")


NO_REQ = re.compile(r"^(沒問題|沒有|沒了|沒有特別.*|無|不用|不需要|都可以|都行|ok|好|好的|可以)[。.!！\s]*$", re.I)


def _subseq(a, b):
    it = iter(b)
    return all(c in it for c in a)


def resolve_aliases(S, text):
    """把簡寫對應成辨識結果的完整名稱（筆電→黑色筆記型電腦、白色桌面→白色桌面區域）。
    只在「簡寫恰好對得上一個名稱」且不與已完整寫出的名稱重疊時才替換；對不上就保持原樣。"""
    sc = S["scene"] or {}
    all_names = [x["name"] for x in sc.get("items", []) + sc.get("regions", [])]
    for full in sorted(all_names, key=len, reverse=True):
        if full in text:
            continue
        spans = [(m.start(), m.end()) for o in all_names if o in text for m in re.finditer(re.escape(o), text)]
        done = False
        for n in range(len(full) - 1, 1, -1):
            for i in range(len(text) - n + 1):
                w = text[i:i + n]
                if any(i < e and i + n > st for st, e in spans):
                    continue
                if _subseq(w, full) and sum(_subseq(w, o) for o in all_names) == 1:
                    text, done = text[:i] + full + text[i + n:], True
                    break
            if done:
                break
    return text


def normalize_reply(S, text):
    """送給後端前：「沒問題」→ 依常用勾選補成合法句；其餘做簡稱對應。"""
    waiting, S["await_clarify"] = S.pop("await_clarify", False), False
    if waiting and NO_REQ.match(text.strip()):
        its = S["scene"]["items"]
        return "，".join(f"{i['name']}{'每天用' if S['usage'].get(i['item_id']) else '很少用'}" for i in its)
    return resolve_aliases(S, text)


def apply_agent(S, res):
    st, p = res["status"], res.get("plan")
    if p is not None:
        S["plan"] = p
        S["goto"] = "todo"
    if st != "failed":
        S["plan_started"] = True
    msg = esc(res.get("message"))
    S["qs"] = list(res.get("questions") or []) if st == "needs_input" else []
    if st == "needs_input":
        qs = "\n".join(f"- {esc(q['text'])}" for q in res.get("questions", []))
        hint = grammar_hint(S) if any(q["text"].startswith("請釐清「") for q in res.get("questions", [])) else ""
        S["await_clarify"] = bool(hint)
        return f"{msg}\n\n{qs}{hint}\n\n直接在下方回答，或按輸入框上方的選項即可。"
    if st == "plan_ready":
        return f"✅ 計畫已更新（v{p['plan_version']}）：{msg}\n\n步驟在右側「待辦清單」。有放不下或想查位置，可按輸入框上方的選項。"
    if st == "answered":
        loc = res.get("location")
        if loc:
            return f"{msg}\n\n📍 **最後確認位置**：{names(S)(loc['region_id'])}（{esc(fmt_time(loc['confirmed_at']))}）"
        return f"{msg}\n\n_（沒有已確認位置；文字中若出現位置，僅為建議，並非實際位置）_"
    e = res.get("error") or {}
    hint = "可再送出一次重試" if e.get("retryable") else "此錯誤不建議直接重試"
    return f"⚠️ 本輪未完成：{msg}\n\n原因：{esc(e.get('code'))}（{hint}）。已保存的進度不受影響。"


def _safe(x):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(x))  # ID 來自伺服器，不可直接當路徑


def cache_path(sid, image_id, mime):
    return os.path.join(CACHE_DIR, _safe(sid), _safe(image_id) + EXT.get(mime, ".jpg"))


def cache_uploads(sid, files, refs):
    """上傳成功後，依回傳順序把照片備份到本機（ImageRef 與檔案順序一致為假設）。"""
    for f, ref in zip(files, refs):
        p = cache_path(sid, ref["image_id"], ref.get("mime_type"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        shutil.copyfile(f, p)


def restore_photos(S, refs):
    """回傳 (可顯示的照片路徑, 無法還原的張數)。先找本機備份，找不到再向後端要（需後端提供圖片下載）。"""
    paths, missing = [], 0
    for ref in refs:
        p = cache_path(S["sid"], ref["image_id"], ref.get("mime_type"))
        if not os.path.exists(p):
            got = get_binary(f"/sessions/{S['sid']}/images/{ref['image_id']}")
            if got:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "wb") as fh:
                    fh.write(got[0])
        if os.path.exists(p):
            paths.append(p)
        else:
            missing += 1
    return paths, missing


def chat_file(sid):
    return os.path.join(CACHE_DIR, _safe(sid), "chat.json")


def save_chat(S):
    """把完整對話（含 AI 的辨識摘要、提示、照片）存在本機，切換對話時原樣還原。"""
    if not S.get("sid"):
        return
    d = os.path.join(CACHE_DIR, _safe(S["sid"]))
    try:
        os.makedirs(d, exist_ok=True)
        for m in S["chat"]:
            c = m.get("content")
            if isinstance(c, dict) and c.get("path") and os.path.exists(c["path"]) \
                    and not os.path.abspath(c["path"]).startswith(CACHE_DIR):
                with open(c["path"], "rb") as fh:
                    h = hashlib.sha1(fh.read()).hexdigest()[:12]
                dst = os.path.join(d, f"chat_{h}{os.path.splitext(c['path'])[1].lower() or '.jpg'}")
                if not os.path.exists(dst):
                    shutil.copyfile(c["path"], dst)
                c["path"] = dst
        with open(chat_file(S["sid"]), "w", encoding="utf-8") as fh:
            json.dump(S["chat"], fh, ensure_ascii=False)
    except OSError:
        pass


def load_chat(sid):
    try:
        with open(chat_file(sid), encoding="utf-8") as fh:
            chat = json.load(fh)
    except (OSError, ValueError):
        return None
    return [m for m in chat if not (isinstance(m.get("content"), dict)
                                    and not os.path.exists(m["content"].get("path", "")))]


def reload_session(S):
    r = call(S, "reload", "GET", f"/sessions/{S['sid']}")
    S["scene"] = r.get("scene")
    S["scene_confirmed"] = bool((r.get("scene") or {}).get("confirmed"))
    S["plan"] = r.get("current_plan")
    S["plan_started"] = bool(S["plan"])
    S["qs"] = list(r.get("pending_questions") or [])
    S["locations"] = {x["item_id"]: x for x in r.get("locations", [])}
    photos, missing = restore_photos(S, r.get("images", []))
    msgs, chat, placed = r.get("messages") or [], [], False
    saved = load_chat(S["sid"])
    for m in ([] if saved is not None else msgs):
        if m["role"] == "user" and not placed:  # 照片屬於第一則使用者訊息
            chat += [{"role": "user", "content": {"path": p}} for p in photos]
            placed = True
        chat.append({"role": m["role"], "content": esc(m["text"])})
    if not placed and saved is None:
        chat += [{"role": "user", "content": {"path": p}} for p in photos]
    S["chat"] = saved if saved is not None else chat
    first = next((m["text"] for m in msgs if m["role"] == "user"), S["requirement"])
    S["requirement"] = re.split(r"\s*【房間資料】", first)[0].strip() if first else first  # 房間資料不混入 /plans
    if missing and saved is None:
        say(S, "assistant", f"（有 {missing} 張照片無法還原：這台電腦沒有備份，後端也沒有提供圖片下載。）")


# ---------- 對話 ----------
def check_files(files):
    if len(files) > 5:
        raise Notice("一次最多 5 張照片。", drop_files=True)
    for f in files:
        name = os.path.basename(f)
        if os.path.splitext(f)[1].lower() not in (".jpg", ".jpeg", ".png"):
            raise Notice(f"「{name}」不是 JPEG／PNG 圖片。", drop_files=True)
        if os.path.getsize(f) > 10 * 1024 * 1024:
            raise Notice(f"「{name}」超過 10 MiB，請壓縮後再傳。", drop_files=True)
        try:
            with Image.open(f) as im:
                w, h = im.size
        except Exception:
            raise Notice(f"「{name}」無法開啟，請換一張照片。", drop_files=True)
        if min(w, h) < 300:
            raise Notice(f"「{name}」解析度太低（至少 300 像素），AI 看不清楚，請換一張。", drop_files=True)


def room_text(l, w, h, fixed, fav, other):
    lines = []
    if not any(blank(v) for v in (l, w, h)):
        lines.append(f"- 房間大小：{l}×{w}×{h} 公尺（長×寬×高）")
    else:
        lines += [f"- 房間{n}：{v} 公尺" for n, v in (("長", l), ("寬", w), ("高", h)) if not blank(v)]
    for label, v in (("不可移動的物品／區域", fixed), ("最常用的物品", fav), ("其他限制", other)):
        if not blank(v):
            lines.append(f"- {label}：{str(v).strip()}")
    return ("\n【房間資料】\n" + "\n".join(lines)) if lines else ""


def h_chat(S, mm, room):
    mm = mm if isinstance(mm, dict) else {"text": str(mm or ""), "files": []}
    text = (mm.get("text") or "").strip()
    files = [f if isinstance(f, str) else f.get("path") for f in (mm.get("files") or [])]
    if not text and not files:
        raise Notice("請輸入內容或上傳照片。")
    if S["scene"] is None:
        if not files:
            raise Notice("請先按輸入框左邊的迴紋針上傳 1–5 張房間照片，並描述你的需求。")
        check_files(files)
        if not text:
            raise Notice("請再描述一下需求（例如哪些東西太擋路、哪些要放指定位置）。")
    elif not S["scene_confirmed"]:
        raise Notice("請先到右側「辨識結果」檢查，並按「確認辨識並產生計畫」。")
    elif files:
        raise Notice("目前不支援在分析後增補照片；要重來請按右上角「新對話」。")

    for f in files:
        say(S, "user", {"path": f})
    if text:
        say(S, "user", esc(text))

    if S["scene"] is None:
        S["requirement"] = text  # 房間資料只在 analysis 傳給視覺模型
        if not S["sid"]:
            S["sid"] = call(S, "create", "POST", "/sessions", {})["session_id"]
            S["title"] = " ".join(text.split())[:22]
            S["history"].append({"sid": S["sid"], "title": S["title"], "ts": time.time()})
        key = [(os.path.basename(f), os.path.getsize(f)) for f in files]
        if S["uploaded_key"] != key:
            r = call(S, "upload", "POST", f"/sessions/{S['sid']}/images", {"expected_revision": S["revision"]}, files=files)
            S["image_ids"], S["uploaded_key"] = [i["image_id"] for i in r["images"]], key
            cache_uploads(S["sid"], files, r["images"])
        r = call(S, "analysis", "POST", f"/sessions/{S['sid']}/analysis",
                 {"expected_revision": S["revision"], "image_ids": S["image_ids"],
                  "user_message": text + room_text(*room)})
        if not r["scene"].get("regions"):  # 沒辨識到任何收納區域＝不是房間照片
            S["uploaded_key"], S["keep_text"] = None, text
            return NOT_ROOM_MSG
        S["scene"], S["scene_confirmed"], S["goto"] = r["scene"], False, "scene"
        S["usage"] = default_usage(S["scene"], room[4])
        S["orig_conf"] = confirm_ids(S["scene"])
        return scene_md(S)
    text = normalize_reply(S, text)
    if not S["plan_started"]:
        msg = "，".join(x for x in (S["requirement"], text, usage_text(S)) if x)
        S["usage_sent"] = dict(S["usage"])
        return apply_agent(S, call(S, "plan", "POST", f"/sessions/{S['sid']}/plans",
                                   {"expected_revision": S["revision"], "user_message": msg}))
    return apply_agent(S, call(S, "message", "POST", f"/sessions/{S['sid']}/messages",
                               {"expected_revision": S["revision"], "user_message": text}))


def confirm_ids(sc):
    """原本就需要使用者確認的項目：needs_confirmation=True，或出現在 questions 的 related_ids。"""
    ids = {x["item_id"] for x in sc["items"] if x["needs_confirmation"]} | \
          {x["region_id"] for x in sc["regions"] if x["needs_confirmation"]}
    return sorted(ids | {i for q in sc.get("questions") or [] for i in q.get("related_ids") or []})


def default_usage(scene, fav_text):
    """依「房間資料」裡填的常用物品，預先勾選名稱相符的物品。"""
    toks = [t for t in re.split(r"[、,，;；\s]+", str(fav_text or "")) if t]
    return {i["item_id"]: any(t in i["name"] or i["name"] in t for t in toks) for i in scene["items"]}


def usage_text(S):
    u = S.get("usage", {})
    return "，".join(f"{i['name']}每天用" for i in S["scene"]["items"] if u.get(i["item_id"]))


def sig(S):
    return json.dumps([S["scene"], S["scene_confirmed"], S["locations"], bool(S["plan"])], sort_keys=True, default=str)


def finish(S, before, box):
    if sig(S) != before:
        S["ver"] += 1
    for h in S["history"]:
        if h["sid"] == S["sid"]:
            h["ts"] = time.time()
    save_chat(S)
    goto = S.pop("goto", None)
    return (S, S["chat"], box, gr.Tabs(selected=goto) if goto else gr.update(), *render(S), S["history"], *quick_updates(S))


def chat_send(S, mm, *room):
    mark, before = len(S["chat"]), sig(S)
    try:
        reply, box = h_chat(S, mm, room), {"text": "", "files": []}
    except Notice as n:
        del S["chat"][mark:]
        reply, box = str(n), ({**mm, "files": []} if n.drop_files and isinstance(mm, dict) else mm)
    except ApiError as e:
        del S["chat"][mark:]
        reply, box = explain(S, e), mm  # 輸入保留，方便沿用原請求重送
    keep = S.pop("keep_text", None)
    if keep:  # 不是房間照片：清掉照片、保留需求文字
        box = {"text": keep, "files": []}
    say(S, "assistant", reply)
    return finish(S, before, box)


def panel(fn):
    """面板動作：結果以對話泡泡呈現。"""
    def wrapper(S, *args):
        before = sig(S)
        try:
            msg = fn(S, *args)
            if msg:
                say(S, "assistant", msg)
        except Notice as n:
            say(S, "assistant", str(n))
        except ApiError as e:
            say(S, "assistant", explain(S, e))
        return finish(S, before, gr.update())
    return wrapper


def need(S, confirmed=False):
    if not S["sid"]:
        return "請先在對話窗上傳照片並描述需求。"
    if confirmed and not S["scene_confirmed"]:
        return "請先確認辨識結果。"


def clean_questions(scene):
    """送出確認前：移除已勾「已確認」的 ID；原本有 related_ids 但被清空的題目整題刪除。"""
    sc = json.loads(json.dumps(scene))
    pending = {x["item_id"] for x in sc["items"] if x["needs_confirmation"]} | \
              {x["region_id"] for x in sc["regions"] if x["needs_confirmation"]}
    kept = []
    for q in sc.get("questions") or []:
        ids = q.get("related_ids") or []
        new = [i for i in ids if i in pending]
        if ids and not new:
            continue
        kept.append({**q, "related_ids": new})
    sc["questions"] = kept
    return sc


def h_confirm(S):
    if (m := need(S)) or not S["scene"]:
        raise Notice(m or "請先分析照片。")
    if S["plan_started"]:
        raise Notice("已建立計畫，辨識不能再修改；請用對話回報調整。")
    sc = S["scene"]
    if not sc["regions"] or not sc["items"]:
        gr.Warning("至少要有一個收納區域和一件物品")
        raise Notice("⚠️ 至少要有一個收納區域和一件物品才能產生計畫，請到「辨識結果」用「＋ 新增」補上。")
    unk = [esc(r["name"]) for r in sc["regions"] if r["availability"] == "unknown"]
    if unk:
        gr.Warning("還有區域的可用狀態是「未知」")
        raise Notice(f"⚠️ 這些區域的可用狀態還是「未知」：{'、'.join(unk)}。請到「辨識結果」改選「可用」或「不可用」。")
    bad = [esc(x["name"]) for x in sc["regions"] + sc["items"] if x["needs_confirmation"]]
    if bad:
        gr.Warning(f"還有 {len(bad)} 項沒勾「已確認」")
        raise Notice(f"⚠️ 還有 {len(bad)} 項沒勾「已確認」：{'、'.join(bad)}。請全部檢查並勾選後才能繼續（沒勾的項目下方有紅字提醒）。")
    by_name = {i["name"]: bool(S["usage"].get(i["item_id"])) for i in sc["items"]}  # 新增物品的暫時 ID 會被換掉
    r = call(S, "confirm", "PUT", f"/sessions/{S['sid']}/scene/confirmation",
             {"expected_revision": S["revision"], "scene": clean_questions(S["scene"])})
    S["scene"], S["scene_confirmed"] = r["scene"], True
    S["usage"] = {i["item_id"]: by_name.get(i["name"], False) for i in S["scene"]["items"]}
    S["usage_sent"] = dict(S["usage"])
    say(S, "assistant", "✅ 辨識已確認，正在產生計畫…")
    msg = "，".join(x for x in (S["requirement"].strip(), usage_text(S)) if x)
    return apply_agent(S, call(S, "plan", "POST", f"/sessions/{S['sid']}/plans",
                               {"expected_revision": S["revision"], "user_message": msg}))


def h_usage_update(S):
    if m := need(S, True):
        raise Notice(m)
    if not S["plan_started"]:
        raise Notice("目前還沒有計畫，請先回答 AI 的問題；常用設定會一起送出。")
    old, new = S.get("usage_sent", {}), S["usage"]
    parts = [f"{i['name']}{'每天用' if new.get(i['item_id']) else '很少用'}"
             for i in S["scene"]["items"] if bool(old.get(i["item_id"])) != bool(new.get(i["item_id"]))]
    if not parts:
        raise Notice("常用設定沒有變更。")
    msg = "，".join(parts)
    say(S, "assistant", f"已送出常用變更：{msg}，正在更新計畫…")
    res = call(S, "message", "POST", f"/sessions/{S['sid']}/messages",
               {"expected_revision": S["revision"], "user_message": msg})
    S["usage_sent"] = dict(new)
    return apply_agent(S, res)


def h_complete(S, sel):
    if m := need(S, True):
        raise Notice(m)
    p = S["plan"]
    if not p:
        raise Notice("還沒有計畫。")
    todo = [s for s in p["steps"] if s["step_id"] in set(sel or []) and s["status"] != "completed"]
    if not todo:
        raise Notice("沒有新勾選的步驟。整理好物品後先勾選，再按確認。")
    n, lines = names(S), []
    try:
        for s in todo:
            r = call(S, "complete", "POST", f"/sessions/{S['sid']}/steps/{s['step_id']}/completion",
                     {"expected_revision": S["revision"], "plan_version": p["plan_version"]})
            s.update(r["step"])
            for x in r["locations"]:
                S["locations"][x["item_id"]] = x
                lines.append(f"- {n(x['item_id'])} → {n(x['region_id'])}")
    except ApiError:
        if lines:
            say(S, "assistant", "✅ 已先記錄：\n" + "\n".join(lines))
        raise
    done = [s["step_id"] for s in p["steps"] if s["status"] == "completed"]
    return "✅ 已記錄物品位置：\n" + "\n".join(lines) + "\n\n" + remind_md(S, done)


def h_todo_preview(S, sel):
    return remind_md(S, sel)


def h_search(S, q):
    q = (q or "").strip().lower()
    if not q:
        return ""
    if not S["sid"] or not S["scene"]:
        return "還沒有物品資料。請先在對話窗上傳照片。"
    hits = [i for i in S["scene"]["items"] if i["name"].lower() in q or q in i["name"].lower()][:8]
    if not hits:
        return f"找不到名稱含「{esc(q)}」的物品。可以換個關鍵字，或直接在對話窗問 AI。"
    n, out = names(S), []
    try:
        for it in hits:
            r = call(S, "query", "GET", f"/sessions/{S['sid']}/items/{it['item_id']}/location")
            loc = r.get("location")
            if loc:
                out.append(f"📍 **{esc(it['name'])}**：{n(loc['region_id'])}（{esc(fmt_time(loc['confirmed_at']))}）")
            elif r.get("suggested_region_id"):
                out.append(f"❔ **{esc(it['name'])}**：沒有確認紀錄　💡 建議位置 {n(r['suggested_region_id'])}（尚未確認，不代表實際位置）")
            else:
                out.append(f"❔ **{esc(it['name'])}**：沒有任何位置紀錄")
    except ApiError as e:
        return explain(S, e)
    return "\n\n".join(out)


def h_save_item(S, iid, new_name, new_region):
    if m := need(S, True):
        raise Notice(m)
    it, cur = find(S, "item", iid), S["locations"].get(iid)
    name, warn = check_name(S, "item", iid, new_name)
    if warn:
        raise Notice(f"⚠️ {warn}")
    msgs = []
    if new_region and (not cur or cur["region_id"] != new_region):
        r = call(S, "locconfirm", "POST", f"/sessions/{S['sid']}/locations/confirmations",
                 {"expected_revision": S["revision"], "item_id": iid, "region_id": new_region})
        S["locations"][iid] = r["location"]
        msgs.append(f"位置改為 {names(S)(new_region)}")
    if name != it["name"]:
        try:
            call(S, "rename", "PATCH", f"/sessions/{S['sid']}/items/{iid}",
                 {"expected_revision": S["revision"], "name": name})
        except ApiError as e:
            if e.http in (404, 405) and e.code not in ("SESSION_NOT_FOUND", "ITEM_NOT_FOUND"):
                raise Notice("⚠️ 後端目前還不支援修改物品名稱（需新增 `PATCH /sessions/{sid}/items/{item_id}`，見 README）。"
                             + ("　位置已更新。" if msgs else ""))
            raise
        it["name"] = name
        msgs.append(f"名稱改為「{esc(name)}」")
    if not msgs:
        return "沒有變更。"
    return f"✅ 「{esc(it['name'])}」已更新：" + "、".join(msgs)


def reset_in_place(S):
    """清空目前對話（保留對話紀錄清單）。"""
    new = new_state()
    new["history"], new["ver"] = S["history"], S["ver"] + 1
    S.clear()
    S.update(new)


def new_chat(S):
    reset_in_place(S)
    S["goto"] = "room"
    return finish(S, "", {"text": "", "files": []})


def forget(S, sid):
    S["history"] = [h for h in S["history"] if h["sid"] != sid]
    shutil.rmtree(os.path.join(CACHE_DIR, _safe(sid)), ignore_errors=True)


def h_open(S, sid):
    """從左側對話紀錄切回先前的對話。"""
    if sid == S["sid"]:
        return None
    reset_in_place(S)
    S["sid"] = sid
    try:
        reload_session(S)
    except ApiError as e:
        if e.http == 404:
            forget(S, sid)
            S["sid"] = None
            raise Notice("找不到這段對話（伺服器上可能已被清除），已從紀錄移除。")
        S["sid"] = None
        raise
    S["goto"] = "todo" if S["plan"] else ("scene" if S["scene"] else "room")
    S["usage"] = {}
    return None


def h_forget(S, sid):
    """從紀錄移除並刪除本機的照片備份；不會刪除伺服器上的資料。"""
    forget(S, sid)
    if sid == S["sid"]:
        reset_in_place(S)
        S["goto"] = "room"
    S["ver"] += 1
    return None


def on_load(hist, S):
    S["history"] = list(hist or [])
    S["ver"] += 1
    return S, str(S["ver"])


# ---------- 辨識結果：逐列元件（修改即時檢查、即時生效）----------
def warn_text(kind, x):
    if not x["needs_confirmation"]:
        return ""
    if kind == "region" and x["availability"] == "unknown":
        t = "⚠️ 可用狀態還是「未知」：請先選「可用」或「不可用」，再勾「已確認」。"
    else:
        t = "⚠️ 這項還沒勾「已確認」，請檢查後勾選；全部勾選才能繼續。"
    return f"<small style='color:#d9381e'>{t}</small>"


def warn_update(kind, x):
    t = warn_text(kind, x)
    return gr.update(value=t, visible=bool(t))


def region_row(S, r, locked):
    """回傳名稱欄位；名稱的即時檢查由 scene_panel 統一註冊（需要同步更新物品的下拉選單）。"""
    rid = r["region_id"]
    with gr.Row():
        nm = gr.Textbox(value=r["name"], label="區域名稱", scale=3, max_lines=1, interactive=not locked)
        av = gr.Dropdown(AVAIL_CH, value=AVAIL.get(r["availability"], "未知"), label="可用狀態", scale=2,
                         interactive=not locked)
        if not locked:
            rm = gr.Button("🗑 刪除", size="sm", scale=0, min_width=84, elem_classes="rm-btn")
    with gr.Row():
        ok = gr.Checkbox(value=not r["needs_confirmation"], label="已確認",
                         interactive=not locked, scale=1, min_width=100)
    wn = gr.Markdown(warn_text("region", r), visible=bool(warn_text("region", r))) if not locked else None
    with gr.Row():
        boxes = [gr.Textbox(value=fmt((r.get("dimensions") or {}).get(key)), label=f"{lab} (cm)", placeholder="未知",
                            max_lines=1, interactive=not locked, scale=1) for key, lab in DIMS]

    def on_avail(S, v, rid=rid):
        reg = find(S, "region", rid)
        if reg is None:
            return gr.update(), gr.update()
        reg["availability"] = AVAIL_REV[v]
        if reg["availability"] == "unknown":  # scene.py：未知狀態必須標示需確認
            reg["needs_confirmation"] = True
            return gr.update(value=False), warn_update("region", reg)
        return gr.update(), warn_update("region", reg)

    def on_dim(S, text, rid, key, lab):
        reg = find(S, "region", rid)
        if reg is None:
            return text
        dims = reg.setdefault("dimensions", {})
        v, msg = parse_num(text, f"{reg['name']}的{lab}", dims.get(key), 5000)
        if msg:
            gr.Warning(msg)
        dims[key] = v
        return fmt(v)

    def on_ok(S, v, rid=rid):
        reg = find(S, "region", rid)
        if reg is None:
            return gr.update(), gr.update()
        if v and reg["availability"] == "unknown":
            gr.Warning("可用狀態是「未知」時不能勾已確認，請先選「可用」或「不可用」。")
            reg["needs_confirmation"] = True
            return gr.update(value=False), warn_update("region", reg)
        reg["needs_confirmation"] = not v
        return gr.update(), warn_update("region", reg)

    def on_del(S, rid=rid):
        x = find(S, "region", rid)
        if x:
            drop_entity(S, "region", rid)
            gr.Info(f"已刪除區域「{x['name']}」")
        S["ver"] += 1
        return S, str(S["ver"])

    if not locked:
        av.input(on_avail, [state, av], [ok, wn], show_progress="hidden")
        ok.input(on_ok, [state, ok], [ok, wn], show_progress="hidden")
        rm.click(None, None, None, js=BLUR_JS)
        rm.click(on_del, [state], [state, ver], show_progress="hidden")
    for box, (key, lab) in zip(boxes, DIMS):
        fn = lambda S, t, rid=rid, key=key, lab=lab: on_dim(S, t, rid, key, lab)
        box.blur(fn, [state, box], box, show_progress="hidden")
        box.submit(fn, [state, box], box, show_progress="hidden")
    return nm


def item_row(S, it, locked):
    iid = it["item_id"]
    regs = [(r["name"], r["region_id"]) for r in S["scene"]["regions"]]
    with gr.Row():
        nm = gr.Textbox(value=it["name"], label="物品名稱", scale=3, max_lines=1, interactive=not locked)
        ob = gr.Dropdown(regs, value=it.get("observed_region_id"), label="照片中的位置", scale=3,
                         interactive=not locked)
        if not locked:
            rm = gr.Button("🗑 刪除", size="sm", scale=0, min_width=84, elem_classes="rm-btn")
    with gr.Row():
        fav = gr.Checkbox(value=bool(S["usage"].get(iid)), label="常用（經常拿取）", interactive=True, scale=1,
                          min_width=140)  # 確認後仍可調整，改完按下方按鈕更新計畫
        ok = gr.Checkbox(value=not it["needs_confirmation"], label="已確認",
                         interactive=not locked, scale=1, min_width=100)
    wn = gr.Markdown(warn_text("item", it), visible=bool(warn_text("item", it))) if not locked else None
    if it.get("observation"):
        tag = "備註" if it["observation"] == MANUAL else "AI 觀察"
        gr.Markdown(f"<small style='color:#9a958a'>{tag}：{esc(it['observation'])}</small>")

    def on_name(S, text, iid=iid):
        v, msg = check_name(S, "item", iid, text)
        x = find(S, "item", iid)
        if msg:
            gr.Warning(msg)
        elif x:
            x["name"] = v
        return v

    def on_obs(S, v, iid=iid):
        x = find(S, "item", iid)
        if x:
            x["observed_region_id"] = v

    def on_ok(S, v, iid=iid):
        x = find(S, "item", iid)
        if x is None:
            return gr.update()
        x["needs_confirmation"] = not v
        return warn_update("item", x)

    def on_fav(S, v, iid=iid):
        S["usage"][iid] = bool(v)

    def on_del(S, iid=iid):
        x = find(S, "item", iid)
        if x:
            drop_entity(S, "item", iid)
            gr.Info(f"已刪除物品「{x['name']}」")
        S["ver"] += 1
        return S, str(S["ver"])

    fav.input(on_fav, [state, fav], None, show_progress="hidden")
    nm.blur(on_name, [state, nm], nm, show_progress="hidden")
    nm.submit(on_name, [state, nm], nm, show_progress="hidden")
    ob.input(on_obs, [state, ob], None, show_progress="hidden")
    if not locked:
        ok.input(on_ok, [state, ok], wn, show_progress="hidden")
        rm.click(None, None, None, js=BLUR_JS)
        rm.click(on_del, [state], [state, ver], show_progress="hidden")
    return ob


def add_entity(S, kind):
    """新增一列空白的區域／物品；ID 先用 new: 開頭的暫時 ID，確認時由後端配發正式 ID。"""
    sc = S["scene"]
    if kind == "region":
        sc["regions"].append({"region_id": tmp_id(S, "region"), "name": uniq_name(S, "region", "新區域"),
                              "availability": "available", "needs_confirmation": False,
                              "dimensions": {"width_cm": None, "depth_cm": None, "height_cm": None}})
    else:
        sc["items"].append({"item_id": tmp_id(S, "item"), "name": uniq_name(S, "item", "新物品"),
                            "observed_region_id": None, "observation": MANUAL, "needs_confirmation": False})
    S["ver"] += 1
    return S, str(S["ver"])


# ---------- 介面 ----------
GREETING = ("### 你好，今天想整理哪裡？\n\n"
            "按下方輸入框左邊的迴紋針上傳房間照片，再說說你的需求。\n\n"
            "<small>照片請拍到書桌、書架、抽屜等收納空間</small>")

with gr.Blocks(title="Help me tidy") as demo:
    state = gr.State(new_state())
    history = gr.BrowserState([], storage_key="tidy_history", secret="help-me-tidy-demo")  # 對話紀錄存在這個瀏覽器
    ver = gr.Textbox(visible=False)
    meta = gr.Markdown(visible=False)

    with gr.Sidebar(position="left", open=True, width=280):
        gr.Markdown("### 🧹 Help me tidy")
        b_new = gr.Button("＋ 新對話", variant="primary")
        gr.Markdown("**對話紀錄**")

        @gr.render(inputs=[state], triggers=[ver.change])
        def history_panel(S):
            hs = sorted(S["history"], key=lambda h: -h["ts"])
            if not hs:
                gr.Markdown("<small style='color:#9a958a'>還沒有對話。上傳照片開始第一段整理吧。</small>")
                return
            for h in hs:
                with gr.Row(elem_classes="hist-row"):
                    b = gr.Button(h["title"] or "（未命名）", size="sm", scale=6, min_width=60,
                                  elem_classes=["hist-cur"] if h["sid"] == S["sid"] else [])
                    d = gr.Button("✕", size="sm", scale=1, min_width=36)
                b.click(panel(lambda S, sid=h["sid"]: h_open(S, sid)), [state], common, trigger_mode="once")
                d.click(panel(lambda S, sid=h["sid"]: h_forget(S, sid)), [state], common, trigger_mode="once")

    with gr.Row(equal_height=False, elem_id="main-row"):
        with gr.Column(scale=6, elem_id="chat-col"):
            chat = gr.Chatbot(height="calc(100vh - 150px)", show_label=False, elem_id="chat", placeholder=GREETING,
                          group_consecutive_messages=False)
            with gr.Column(elem_id="input-col"):
                with gr.Row(visible=False, elem_id="quick-row") as qrow:
                    qb = [gr.Button("", visible=False, size="sm", elem_classes="qbtn") for _ in range(QN)]
                mm = gr.MultimodalTextbox(show_label=False, file_types=["image"], file_count="multiple", lines=1,
                                          max_lines=6, placeholder="描述你的需求，例如：課本不要放抽屜，水壺每天用",
                                          elem_id="mm-box")
        with gr.Column(scale=5, elem_id="panel"):
            with gr.Tabs() as tabs:
                with gr.Tab("房間資料", id="room"):
                    gr.Markdown("選填。填得越準，建議越貼近你的房間；會和第一則訊息一起送出。")
                    gr.Markdown("**房間大小**（公尺）")
                    with gr.Row():
                        r_l = gr.Textbox(label="長", placeholder="例：4", max_lines=1)
                        r_w = gr.Textbox(label="寬", placeholder="例：3", max_lines=1)
                        r_h = gr.Textbox(label="高", placeholder="例：2.5", max_lines=1)
                    r_fixed = gr.Textbox(label="不可移動的物品／區域", placeholder="例：書桌、衣櫃", max_lines=2)
                    r_fav = gr.Textbox(label="最常用的物品", placeholder="例：課本、筆電", max_lines=2)
                    r_other = gr.Textbox(label="其他限制", placeholder="例：書要放書架", max_lines=2)
                with gr.Tab("辨識結果", id="scene"):
                    @gr.render(inputs=[state], triggers=[demo.load, ver.change])
                    def scene_panel(S):
                        sc = S["scene"]
                        if not sc:
                            gr.Markdown("尚無資料。\n\n在左側上傳房間照片並送出後，AI 辨識的結果會顯示在這裡，你可以修改再確認。")
                            return
                        locked = S["scene_confirmed"]
                        gr.Markdown("✅ 已確認。物品名稱請到「物品位置」修改；「常用」仍可調整，改完按最下方按鈕更新計畫。" if locked
                                    else "檢查 AI 看到的內容，錯的直接改，辨識漏掉或多出來的可以新增／刪除，改完即時生效。")
                        if sc.get("questions") and not locked:
                            gr.Markdown("**AI 想請你確認**\n" + "\n".join(f"- {esc(q['text'])}" for q in sc["questions"]))
                        gr.Markdown("#### 收納區域")
                        rboxes = [region_row(S, r, locked) for r in sc["regions"]]
                        if not locked:
                            ar = gr.Button("＋ 新增區域", size="sm")
                            ar.click(None, None, None, js=BLUR_JS)
                            ar.click(lambda S: add_entity(S, "region"), [state], [state, ver], show_progress="hidden")
                        gr.Markdown("#### 物品")
                        idds = [item_row(S, it, locked) for it in sc["items"]]
                        if not locked:
                            ai = gr.Button("＋ 新增物品", size="sm")
                            ai.click(None, None, None, js=BLUR_JS)
                            ai.click(lambda S: add_entity(S, "item"), [state], [state, ver], show_progress="hidden")
                        for r, rbox in zip(sc["regions"], rboxes):
                            def on_rname(S, text, rid=r["region_id"], n=len(idds)):
                                v, msg = check_name(S, "region", rid, text)
                                if msg:
                                    gr.Warning(msg)
                                elif find(S, "region", rid):
                                    find(S, "region", rid)["name"] = v
                                regs = [(x["name"], x["region_id"]) for x in S["scene"]["regions"]]
                                return (v, *[gr.update(choices=regs) for _ in range(n)])  # 只更新下拉，不重繪表單
                            rbox.blur(on_rname, [state, rbox], [rbox, *idds], show_progress="hidden")
                            rbox.submit(on_rname, [state, rbox], [rbox, *idds], show_progress="hidden")
                        if not locked:
                            b = gr.Button("確認辨識並產生計畫", variant="primary", elem_id="confirm-btn")
                            b.click(None, None, None, js=BLUR_JS)
                            b.click(panel(h_confirm), [state], common, trigger_mode="once")
                        else:
                            b2 = gr.Button("套用常用變更並更新計畫", variant="primary", elem_id="confirm-btn")
                            b2.click(None, None, None, js=BLUR_JS)
                            b2.click(panel(h_usage_update), [state], common, trigger_mode="once")
                with gr.Tab("待辦清單", id="todo"):
                    plan_info = gr.Markdown("_尚無計畫。確認辨識結果後，AI 會產生整理步驟。_")
                    todo = gr.CheckboxGroup(choices=[], label="整理步驟（整理好一項就勾一項，可以跳著勾）", elem_id="todo")
                    remind = gr.Markdown()
                    b_done = gr.Button("我已把勾選的物品移到指定位置，確認完成", variant="primary")
                    with gr.Accordion("配置與理由", open=False):
                        plan_table = gr.Markdown(elem_id="plan-table")
                with gr.Tab("物品位置", id="loc"):
                    q = gr.Textbox(label="查詢物品", placeholder="輸入物品名稱，例如：課本（Enter 查詢）", max_lines=1)
                    q_out = gr.Markdown()
                    gr.Markdown("#### 管理物品")

                    @gr.render(inputs=[state], triggers=[demo.load, ver.change])
                    def mgmt_panel(S):
                        sc = S["scene"]
                        if not sc or not S["scene_confirmed"]:
                            gr.Markdown("確認辨識結果後，可以在這裡修改物品名稱，並記錄物品現在放在哪裡。")
                            return
                        regs = [(r["name"], r["region_id"]) for r in sc["regions"]]
                        for it in sc["items"]:
                            loc = S["locations"].get(it["item_id"])
                            with gr.Row():
                                nm = gr.Textbox(value=it["name"], label="名稱", scale=3, max_lines=1, interactive=True)
                                lc = gr.Dropdown(choices=regs, value=loc["region_id"] if loc else None, scale=3, interactive=True,
                                                 label="目前位置" if loc else "目前位置（尚未確認）")
                                sv = gr.Button("儲存", scale=1, min_width=70)
                            sv.click(None, None, None, js=BLUR_JS)
                            sv.click(panel(lambda S, n, l, iid=it["item_id"]: h_save_item(S, iid, n, l)),
                                     [state, nm, lc], common, trigger_mode="once")

    b_help = gr.Button("?", elem_id="help-btn")

    common = [state, chat, mm, tabs, plan_info, todo, remind, plan_table, meta, ver, history, qrow, *qb]
    room_in = [r_l, r_w, r_h, r_fixed, r_fav, r_other]

    # 房間大小：離開欄位（或按 Enter）即檢查
    for box, label in ((r_l, "長"), (r_w, "寬"), (r_h, "高")):
        def fix_room(text, label=label):
            v, msg = parse_num(text, f"房間{label}", None, 50)
            if msg:
                gr.Warning(msg)
            return fmt(v)
        box.blur(fix_room, box, box)
        box.submit(fix_room, box, box)

    def qclick(i):
        def fn(S, cur, *room):
            opts = S.get("quick") or []
            if i >= len(opts):
                return finish(S, sig(S), gr.update())
            o = opts[i]
            if o["kind"] == "confirm":
                return panel(h_confirm)(S)
            out = list(chat_send(S, {"text": o["text"], "files": []}, *room))
            out[2] = cur  # 輸入框維持使用者原本打的內容
            return tuple(out)
        return fn

    for i, b in enumerate(qb):
        b.click(qclick(i), [state, mm, *room_in], common, trigger_mode="once")

    mm.submit(chat_send, [state, mm, *room_in], common, trigger_mode="once")
    b_done.click(panel(h_complete), [state, todo], common, trigger_mode="once")
    todo.input(h_todo_preview, [state, todo], remind)
    q.submit(h_search, [state, q], q_out)
    b_new.click(new_chat, [state], common)
    demo.load(on_load, [history, state], [state, ver])
    b_help.click(None, None, None, js="() => window.tidyTour()")
    demo.load(None, None, None, js="() => { try { if (!localStorage.getItem('tidyTourDone')) setTimeout(window.tidyTour, 900); } catch (e) { setTimeout(window.tidyTour, 900); } }")

if __name__ == "__main__":
    print("API base:", BASE)
    demo.queue(default_concurrency_limit=4).launch(
        theme=gr.themes.Base(primary_hue="orange", neutral_hue="stone", font=["system-ui", "sans-serif"]),
        css=CSS, head=HEAD, allowed_paths=[CACHE_DIR])
