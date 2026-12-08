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
from pathlib import Path

import gradio as gr
from PIL import Image

from api_client import BASE, ApiError, call, get_binary
from layout_view import BOARD_CSS, BOARD_JS, CELL_NAMES, layout_model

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
(function () {
  function clearStale() {
    document.querySelectorAll('#chat .error, #input-col .error, #mm-box .error, #panel .error').forEach(function (el) {
      if (el.closest('.toast-wrap, .toast-body')) return;
      var box = el.closest('.wrap') || el;
      box.style.display = 'none';
    });
  }
  var timer = null;
  new MutationObserver(function () {
    var t = document.querySelector('.toast-wrap');
    if (t && t.textContent.indexOf('Could not parse server response') >= 0 && !timer) {
      timer = setTimeout(function () { clearStale(); setTimeout(clearStale, 1500); timer = null; }, 500);
    }
  }).observe(document.body, {childList: true, subtree: true});
})();
(function () {
  var MSG = ["嗨～歡迎來到 Help me tidy！📦✨", "把房間照片交給我，我來幫你規劃～",
             "一步一步來，整理完會很有成就感喔！💪", "今天想整理哪裡呢？",
             "放不下也沒關係，回報我就會幫你調整～", "辛苦了，記得喝口水休息一下 ☕"];
  var n = 0, timer = null;
  function say(text, ms) {
    var m = document.querySelector('.mascot'); if (!m) return;
    var b = m.querySelector('.mascot-say'); if (!b) return;
    b.textContent = text; b.classList.add('show');
    m.classList.remove('hop'); void m.offsetWidth; m.classList.add('hop');
    clearTimeout(timer); timer = setTimeout(function () { b.classList.remove('show'); }, ms || 3500);
  }
  document.addEventListener('click', function (e) {
    if (e.target.closest && e.target.closest('.mascot')) say(MSG[n++ % MSG.length]);
  });
  var tries = 0, iv = setInterval(function () {
    tries++;
    if (document.querySelector('.mascot')) {
      clearInterval(iv);
      setTimeout(function () { say("歡迎！點點我打招呼～", 4000); }, 600);
    } else if (tries > 40) clearInterval(iv);
  }, 250);
})();
(function () {
  var mo = new MutationObserver(function () {
    document.querySelectorAll('.toast-body, .toast-text').forEach(function (el) {
      if (el.textContent && el.textContent.indexOf('Could not parse server response') !== -1) {
        el.textContent = '連線逾時或伺服器暫時無回應，請再試一次。';
      }
    });
  });
  mo.observe(document.documentElement, {childList: true, subtree: true});
})();
(function () {
  var pending = false;
  function fit() {
    pending = false;
    var l = document.querySelector('#hist-list'), m = document.querySelector('.mascot-wrap');
    if (!l || !m) return;
    var h = Math.max(60, m.getBoundingClientRect().top - l.getBoundingClientRect().top - 10);
    l.style.setProperty('max-height', h + 'px', 'important');
  }
  function schedule() { if (!pending) { pending = true; requestAnimationFrame(fit); } }
  window.addEventListener('resize', schedule);
  new MutationObserver(schedule).observe(document.documentElement, {childList: true, subtree: true});
  setTimeout(schedule, 500);
})();
</script>
"""

CSS = """
:root {--bg:#fff7ef; --ink:#3b2f2a; --muted:#8c7a6e; --accent:#f4672e; --line:#f6e1d1;
       --card:rgba(255,255,255,.78); --field:#fff0e3; --side:rgba(255,238,222,.72); --cur:#ffe0c8;
       --shadow:rgba(214,120,60,.16);
       --grad:radial-gradient(circle at 30% 18%, rgba(255,190,80,.65) 0 2px, transparent 3px),
         radial-gradient(circle at 90% 75%, rgba(255,190,80,.55) 0 2px, transparent 3px),
         radial-gradient(circle at 8% 62%, rgba(255,170,90,.55) 0 2px, transparent 3px),
         radial-gradient(ellipse 55% 45% at 6% 4%, rgba(255,176,140,.70), transparent 70%),
         radial-gradient(ellipse 50% 45% at 96% 10%, rgba(255,226,140,.75), transparent 70%),
         radial-gradient(ellipse 60% 50% at 55% 100%, rgba(255,200,150,.55), transparent 70%),
         linear-gradient(135deg,#ffd6bd 0%,#ffe8b8 48%,#fff8e8 100%);
       --fav-bg:#ffe9a8; --fav-ink:#8a5a00; --ok-bg:#d3f4e1; --ok-ink:#1f7a4d;
       --obs-bg:#fff4dc; --tip-bg:linear-gradient(135deg,#fff3c4,#ffe29a); --tip-ink:#6b4a00;
       --warn-bg:#fff0d9; --warn-ink:#b4430d; --del-bg:#ffe0dc; --del-ink:#c2410c; --panel-solid:#fff4e8;
       --btn-grad:linear-gradient(135deg,#ff9a4d,#f4672e); --btn-ink:#fff; --btn-glow:rgba(244,103,46,.30);
       --bad-bg:#ffe1e1; --bad-ink:#c0392b; --bad-line:rgba(224,70,70,.55);
       --qok-bg:#d9f7e6; --qok-ink:#1f7a4d; --qok-line:rgba(60,190,120,.50);
       --pill-bg:linear-gradient(135deg,#fff1e2,#ffe3c9); --pill-cur:linear-gradient(135deg,#ffe9b0,#ffd0a8);
       --red-bg:#ffd9d9; --red-ink:#b91c1c; --red-line:#e53935;}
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
#input-col {background: transparent !important; border: none !important; box-shadow: none !important; padding: 0 !important; gap: 8px !important; min-width: 0 !important;}
#quick-row {background: transparent !important; border: none !important; gap: 8px !important; padding: 0 6px !important;}
#quick-row .qbtn {flex: 0 0 auto !important; width: max-content !important; min-width: 0 !important; max-width: 100% !important; border-radius: 999px !important;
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
DARK_VARS = """--bg:#231b32; --ink:#f3ecf6; --muted:#b5a8bb; --accent:#ff9b6b; --line:rgba(255,226,200,.14);
  --card:#2c243b; --field:#352c46; --side:#1c1527; --cur:#3d3152; --shadow:rgba(0,0,0,.42);
  --grad:radial-gradient(circle at 12% 78%, rgba(255,190,120,.55) 0 2px, transparent 3px),
         radial-gradient(circle at 34% 22%, rgba(255,210,150,.45) 0 2px, transparent 3px),
         radial-gradient(circle at 88% 12%, rgba(255,200,140,.40) 0 2px, transparent 3px),
         radial-gradient(circle at 92% 70%, rgba(255,190,120,.35) 0 2px, transparent 3px),
         radial-gradient(ellipse 60% 45% at 100% 100%, rgba(255,160,100,.20), transparent 70%),
         radial-gradient(ellipse 50% 40% at 0% 0%, rgba(255,190,120,.12), transparent 70%),
         linear-gradient(135deg,#231b32 0%,#2e2231 55%,#38282b 100%);
  --fav-bg:#4a3d12; --fav-ink:#fcd34d; --ok-bg:#1e463a; --ok-ink:#4ade80;
  --obs-bg:#322a42; --tip-bg:#423321; --tip-ink:#fcd34d;
  --warn-bg:#423321; --warn-ink:#fcd34d; --del-bg:#5a2d3a; --del-ink:#ffb3b8; --panel-solid:#2c243b;
  --btn-grad:linear-gradient(135deg,#ff7b54,#ffb26b); --btn-ink:#2b1608; --btn-glow:rgba(255,150,90,.45);
  --qok-bg:#1e463a; --qok-ink:#4ade80; --qok-line:rgba(74,222,128,.55);
  --bad-bg:#4a2230; --bad-ink:#ff9aa2; --bad-line:rgba(255,120,130,.60);
  --pill-bg:linear-gradient(135deg,#3a2f4d,#33293f); --pill-cur:linear-gradient(135deg,#5a4630,#4a3a3a);
  --red-bg:#5a1f26; --red-ink:#ffb4b4; --red-line:#ff5c5c;
  color-scheme: dark;"""
CSS = CSS.replace("/*DARK*/", "@media (prefers-color-scheme: dark) {:root {" + DARK_VARS + "}}\n"
                  ".dark, .dark body, .dark .gradio-container {" + DARK_VARS + "}\n"
                  ".dark .sidebar, .dark [class*='sidebar'] {background: var(--side) !important;}\n"
                  "@media (prefers-color-scheme: dark) {.sidebar, [class*='sidebar'] {background: var(--side) !important;}}")

WARM_CSS = """
html {background: transparent !important;}
html body {background: var(--grad) !important; background-color: var(--bg) !important; min-height: 100vh;}
html body gradio-app, html body .gradio-container, html body .gradio-container .app, html body .gradio-container main {
  background: transparent !important;}
#mm-box::before {display: none !important;}
.sidebar {background: var(--side) !important; backdrop-filter: blur(12px);}
#brand {padding: 4px 2px 2px;}
.brand-row {display: flex; align-items: center; gap: 8px;}
.brand-row img {width: 46px; height: auto; filter: drop-shadow(0 2px 4px var(--shadow));}
.brand-name {font-size: 1.4rem; font-weight: 800; color: var(--ink); white-space: nowrap;}
.brand-sub {font-size: .9rem; color: var(--muted); margin-top: 4px;}
.mascot {margin-top: 16px; text-align: center;}
.mascot-wrap {margin-top: auto !important;}
.mascot img {width: 100%; max-width: 120px; height: auto; animation: bob 3s ease-in-out infinite; filter: drop-shadow(0 8px 14px var(--shadow));}
@keyframes bob {0%,100% {transform: translateY(0);} 50% {transform: translateY(-5px);}}
button.primary {background: var(--btn-grad) !important; color: var(--btn-ink) !important;
                border: none !important; border-radius: 20px !important; box-shadow: 0 6px 18px var(--btn-glow);}
#new-btn {position: relative; font-weight: 700; padding: 12px 0 !important;}
.hist-row button {border-radius: 999px !important; background: var(--card); border: 1px solid var(--line);}
.hist-cur {background: var(--cur) !important; border-color: var(--accent) !important;}
#mm-box {border-radius: 28px !important; box-shadow: 0 6px 24px var(--shadow) !important;}
#chat .bot, #chat .message.bot {border-radius: 22px !important; box-shadow: 0 4px 16px var(--shadow) !important;}
#chat .user, #chat .message.user {background: var(--cur) !important; border-radius: 22px !important;}
#panel {background: var(--card) !important; border-radius: 26px !important;
        box-shadow: 0 8px 28px var(--shadow);}
#panel button[role="tab"].selected {color: var(--accent) !important; border-color: var(--accent) !important;}
#panel input:not([type=checkbox]):not([type=radio]), #panel textarea, #panel .wrap-inner {border-radius: 14px !important;}
#todo label {border-radius: 16px !important;}
.tip {position: relative; background: var(--tip-bg); color: var(--tip-ink); border-radius: 18px;
      padding: 12px 38px 12px 16px; margin: 8px 0; line-height: 1.6;}
.tip::after {content: "✨"; position: absolute; right: 12px; bottom: 8px;}
.tidy-card {background: var(--card) !important; border: 1px solid var(--line) !important; border-radius: 20px !important;
            padding: 12px 14px !important; margin-bottom: 12px; gap: 8px !important; box-shadow: 0 4px 16px var(--shadow);}
.obs {background: var(--obs-bg); border-radius: 14px; padding: 8px 12px; font-size: .85rem; color: var(--muted); line-height: 1.5;}
#panel .row > .badge-fav, #panel .row > .badge-ok {min-width: 0 !important; flex: 0 0 auto !important;}
.badge-fav, .badge-ok {background: transparent !important; border: none !important; padding: 0 !important;}
.badge-fav label, .badge-ok label {display: inline-flex; align-items: center; gap: 6px; border-radius: 999px; padding: 6px 14px;
    cursor: pointer; font-weight: 600; background: var(--field); color: var(--muted); border: 1px solid var(--line);}
.badge-fav input, .badge-ok input {position: absolute; opacity: 0; width: 0; height: 0; pointer-events: none;}
.badge-fav label::before {content: "☆";} .badge-ok label::before {content: "○";}
.badge-fav label:has(input:checked) {background: var(--fav-bg); color: var(--fav-ink); border-color: transparent;}
.badge-ok label:has(input:checked) {background: var(--ok-bg); color: var(--ok-ink); border-color: transparent;}
.badge-fav label:has(input:checked)::before {content: "⭐";} .badge-ok label:has(input:checked)::before {content: "✓";}
.badge-ok label:has(input:disabled) {cursor: default;}
#panel .badge-ok label:not(:has(input:checked)) {background: var(--red-bg) !important; color: var(--red-ink) !important;
    border: 2px solid var(--red-line) !important; box-shadow: 0 0 10px color-mix(in srgb, var(--red-line) 45%, transparent);}
#panel .badge-ok label:not(:has(input:checked))::before {content: "!"; font-weight: 900;}
.tidy-card:has(.badge-ok input:not(:checked)) {border-color: var(--bad-line) !important;
    box-shadow: 0 0 0 1px var(--bad-line), 0 4px 16px var(--shadow) !important;}
.mascot-wrap {position: fixed !important; left: 14px; bottom: 12px; z-index: 30; width: auto !important; min-width: 0 !important;
    margin: 0 !important; padding: 0 !important; background: transparent !important; border: none !important;}
.mascot {position: relative; width: 84px; margin: 0; cursor: pointer; user-select: none; -webkit-tap-highlight-color: transparent;}
.mascot img {width: 84px; max-width: 84px;}
.mascot-say {position: absolute; left: 0; bottom: 92px; width: max-content; max-width: 190px; white-space: normal;
    opacity: 0; transform: translateY(6px) scale(.92); transform-origin: 20px 100%; pointer-events: none;
    transition: opacity .2s ease, transform .2s ease; line-height: 1.4;}
.mascot-say.show {opacity: 1; transform: none;}
.mascot.hop img {animation: hop .55s ease;}
@keyframes hop {0% {transform: translateY(0);} 30% {transform: translateY(-16px) rotate(-6deg);}
                60% {transform: translateY(0) rotate(4deg);} 100% {transform: none;}}

/* ===== 精緻按鈕 ===== */
button.primary {border-radius: 999px !important; position: relative; overflow: visible !important; font-weight: 700 !important;
    box-shadow: inset 0 1px 0 rgba(255,255,255,.55), 0 8px 20px var(--btn-glow) !important;
    transition: transform .15s ease, box-shadow .15s ease, filter .15s ease;}
button.primary:hover {transform: translateY(-2px); filter: brightness(1.05);
    box-shadow: inset 0 1px 0 rgba(255,255,255,.6), 0 12px 26px var(--btn-glow) !important;}
button.primary:active {transform: translateY(0) scale(.98);}
button.secondary, #panel button.sm {border-radius: 999px !important; background: var(--pill-bg) !important; color: var(--ink) !important;
    border: 1px solid var(--line) !important; font-weight: 600; transition: transform .15s ease, box-shadow .15s ease;}
button.secondary:hover {transform: translateY(-1px); box-shadow: 0 6px 14px var(--shadow);}
.hist-row button {background: var(--pill-bg) !important; padding: 10px 16px !important; box-shadow: 0 2px 8px var(--shadow);}
.hist-row button:hover {transform: translateY(-1px); box-shadow: 0 6px 14px var(--shadow);}
.hist-cur {background: var(--pill-cur) !important; border-color: var(--accent) !important;}
.hist-row > button:last-child {border-radius: 50% !important; padding: 0 !important; width: 36px !important; min-width: 36px !important;
    max-width: 36px !important; height: 36px !important; flex: 0 0 36px !important;}
#quick-row .qbtn {padding: 10px 18px !important; border-radius: 999px !important; transition: transform .15s ease;}
#quick-row .qbtn:hover {transform: translateY(-2px);}
#mm-box .submit-button, #mm-box button[class*="submit"] {background: var(--btn-grad) !important; color: var(--btn-ink) !important;
    border-radius: 50% !important; box-shadow: inset 0 1px 0 rgba(255,255,255,.5), 0 6px 16px var(--btn-glow) !important;}
#help-btn {background: var(--btn-grad) !important; color: var(--btn-ink) !important; border: none !important;
    box-shadow: inset 0 1px 0 rgba(255,255,255,.5), 0 8px 20px var(--btn-glow) !important; font-weight: 800;}
#panel button[role="tab"] {border-radius: 999px !important; padding: 6px 16px !important; border-bottom: none !important;}
#panel button[role="tab"].selected {background: var(--cur) !important;}
.mascot-say {display: inline-block; margin: 0 0 4px 4px; padding: 6px 14px; border-radius: 18px 18px 18px 4px;
    background: var(--tip-bg); color: var(--tip-ink); font-weight: 700; font-size: .82rem; box-shadow: 0 4px 12px var(--shadow);}
.mascot {text-align: left;}
.mascot img {display: block; margin: 0 auto;}
.warn {background: var(--red-bg); color: var(--red-ink); border: 2px solid var(--red-line); border-radius: 14px;
       padding: 8px 12px; font-size: .88rem; line-height: 1.5; font-weight: 600;}
#panel .rm-btn, .rm-btn {background: var(--del-bg) !important; color: var(--del-ink) !important; border: none !important;
                         border-radius: 14px !important;}
#quick-row .qbtn {background: var(--qok-bg) !important; color: var(--qok-ink) !important; border: 1px solid var(--qok-line) !important;
                  box-shadow: 0 0 14px color-mix(in srgb, var(--qok-line) 60%, transparent); font-weight: 600;}
.panel-title h3, .panel-title {margin: 4px 0 8px !important; font-size: 1.35rem; font-weight: 800;}
#confirm-btn {position: static !important; margin-top: 16px; margin-bottom: 8px;}
#panel .row > .badge-ok, #panel .row > .badge-fav {align-self: center;}
.dark .tidy-card, .dark #panel {border-color: var(--line) !important;}
.tidy-card {width: 100% !important; flex: 0 0 auto !important; overflow: visible !important; break-inside: avoid;
            }
.tidy-card .form, .tidy-card .row, .tidy-card .block {border: none !important; box-shadow: none !important;
            background: transparent !important; padding-left: 0 !important; padding-right: 0 !important;}
.tidy-card .row {flex-wrap: wrap; gap: 10px !important; align-items: flex-end;}
.tidy-card .form {gap: 10px !important;}
#panel {overscroll-behavior: contain;}
#panel .tabs {overflow: visible !important;}
#panel .tab-wrapper, #panel > .tabs > div:has(> [role="tablist"]) {position: sticky !important; top: 0; z-index: 20;
    background: var(--panel-solid); margin-top: -10px; padding-top: 10px; border-radius: 22px 22px 0 0;}
/* 修正對話區雙層捲軸：外層 #chat 不捲動，只讓內層 .bubble-wrap 捲動 */
#chat {overflow: hidden !important;}
#chat .wrapper {height: 100% !important; max-height: 100% !important; overflow: hidden !important;}
#chat .bubble-wrap {height: 100% !important; max-height: 100% !important; overflow-y: auto !important; overscroll-behavior: contain;}
/* 管理物品：左卡片（名稱＋目前位置並排）＋右雙圓形圖示按鈕（沿用原配色） */
#panel .loc-item-row {display: flex !important; flex-wrap: nowrap !important; align-items: center !important;
                     gap: 10px !important; margin-bottom: 12px !important;}
#panel .loc-fields-card {flex: 1 1 auto !important; min-width: 0 !important; margin-bottom: 0 !important;
                         padding: 10px 12px !important; border-radius: 18px !important;}
#panel .loc-fields-row {display: flex !important; flex-wrap: nowrap !important; gap: 10px !important; align-items: flex-end !important;}
#panel .loc-fields-row > * {flex: 1 1 0 !important; min-width: 0 !important;}
#panel .loc-actions-col {display: flex !important; flex-direction: column !important; gap: 6px !important;
                        flex: 0 0 36px !important; width: 36px !important; min-width: 36px !important; max-width: 36px !important;
                        padding: 0 !important; background: transparent !important; border: none !important; box-shadow: none !important;}
#panel .loc-circle-btn {width: 36px !important; min-width: 36px !important; max-width: 36px !important;
                        height: 36px !important; min-height: 36px !important; padding: 0 !important;
                        border-radius: 50% !important; display: inline-flex !important; align-items: center !important;
                        justify-content: center !important; font-size: .95rem !important; line-height: 1 !important;}
#panel .loc-save-btn {background: var(--btn-grad) !important; color: var(--btn-ink) !important; border: none !important;
                      box-shadow: inset 0 1px 0 rgba(255,255,255,.55), 0 4px 12px var(--btn-glow) !important;}
#panel .loc-save-btn:hover {transform: translateY(-1px); filter: brightness(1.05);}
/* 圖一：辨識結果第一排（輸入框＋刪除鈕）水平對齊不換行 */
#panel .scene-top-row {display: flex !important; flex-wrap: nowrap !important; align-items: flex-end !important; gap: 10px !important;}
#panel .scene-top-row > * {min-width: 0 !important;}
#panel .scene-top-row .block {padding-top: 0 !important; padding-bottom: 0 !important; margin-bottom: 0 !important;}
#panel .scene-top-row > .rm-btn {flex: 0 0 auto !important; min-width: 78px !important; height: 42px !important;
    min-height: 42px !important; padding: 0 12px !important; margin: 0 !important; align-self: flex-end !important;
    display: inline-flex !important; align-items: center !important; justify-content: center !important;}
/* 圖二：待辦清單標題與「一鍵全選」水平對齊（高權重覆寫 #panel .row） */
#panel #todo-hdr {display: flex !important; flex-direction: row !important; flex-wrap: nowrap !important;
    align-items: center !important; justify-content: space-between !important; gap: 8px !important; margin: 4px 0 6px !important;}
#panel #todo-hdr > * {min-width: 0 !important; width: auto !important;}
#panel #todo-hdr > :first-child {flex: 1 1 auto !important;}
#panel #todo-hdr > :last-child {flex: 0 0 auto !important;}
#panel #todo-title {padding: 0 !important; margin: 0 !important;}
#panel #todo-title p {margin: 0 !important; color: var(--muted) !important; font-size: .9rem !important; font-weight: 500 !important; line-height: 1.4 !important;}
#panel #todo-all-btn {flex: 0 0 auto !important; width: auto !important; min-width: 0 !important; white-space: nowrap !important;
    padding: 4px 12px !important; font-size: .84rem !important; line-height: 1.3 !important;}
/* 圖三：左側邊欄整體往上對齊「<」收合鈕，並將對話刪除「✕」置中於圓圈內 */
.sidebar {padding-top: 10px !important;}
.sidebar .sidebar-content {padding-top: 0 !important; margin-top: 0 !important;}
.sidebar .sidebar-content > * {margin-top: 0 !important;}
#brand {margin-top: -6px !important; padding: 0 36px 2px 2px !important;}
.hist-row {align-items: center !important;}
.hist-row > button:last-child {display: inline-flex !important; align-items: center !important;
    justify-content: center !important; text-align: center !important; line-height: 1 !important;}
/* UI 微調：側邊欄底色同步右側工具欄、去除下拉選單黑色邊角、移除思考時橘框 */
.sidebar, .dark .sidebar {background: var(--side) !important; border-right: 1px solid var(--line) !important;
    box-shadow: 4px 0 24px var(--shadow) !important;}
.sidebar .sidebar-content, .dark .sidebar .sidebar-content {background: transparent !important;}
#panel .wrap:has(.wrap-inner), #panel .secondary-wrap, #panel .wrap-inner input {
    background: transparent !important; border: none !important; box-shadow: none !important; border-radius: 14px !important;}
#panel .wrap-inner {background: var(--field) !important; border: 1px solid var(--line) !important;
    border-radius: 14px !important; box-shadow: none !important;}
#chat-col #quick-row, #chat-col #quick-row.generating, #chat-col #quick-row.pending,
#chat-col .generating:not(#mm-box):not(.qbtn), #chat-col .pending:not(#mm-box):not(.qbtn),
#chat-col .wrap.default, #chat-col .wrap.translucent, #chat-col .wrap.minimal {
    border: none !important; border-color: transparent !important; outline: none !important; box-shadow: none !important;}
#chat-col #mm-box.generating, #chat-col #mm-box.pending {
    border: 1px solid var(--line) !important; outline: none !important;}
#chat-col #quick-row .wrap.default, #chat-col #quick-row .wrap.translucent, #chat-col #quick-row .wrap.minimal,
#chat-col #quick-row .eta-bar, #chat-col #quick-row .progress-text, #chat-col #quick-row .meta-text,
#chat-col .eta-bar {display: none !important;}
/* 選項在獨立的一行內捲動，關閉鈕留在捲動區外。 */
#quick-row {align-items: center !important; flex-wrap: nowrap !important; min-width: 0 !important;}
#quick-scroll {flex: 1 1 0 !important; flex-wrap: nowrap !important; min-width: 0 !important;
    align-items: center !important; overflow-x: auto !important; overflow-y: hidden !important; padding: 2px 0 !important;}
#quick-scroll .qbtn {white-space: normal !important; overflow-wrap: anywhere; user-select: none;}
#quick-scroll.is-dragging, #quick-scroll.is-dragging .qbtn {cursor: grabbing !important;}
#q-close-btn {flex: 0 0 32px !important; width: 32px !important; min-width: 32px !important;
    max-width: 32px !important; height: 32px !important; min-height: 32px !important; padding: 0 !important;
    border-radius: 50% !important; background: var(--card) !important; color: var(--muted) !important;
    border: 1px solid var(--line) !important; display: inline-flex !important; align-items: center !important;
    justify-content: center !important; font-size: .85rem !important; line-height: 1 !important;}
#q-close-btn:hover {background: var(--cur) !important; color: var(--ink) !important;}
/* 第三張圖：固定頂部選單列完全遮蔽捲動文字並加上層次陰影 */
#panel .tab-wrapper, #panel > .tabs > div:has(> [role="tablist"]) {
    position: sticky !important; top: -10px !important; z-index: 50 !important;
    background: var(--panel-solid) !important; margin: -10px -18px 10px -18px !important;
    padding: 12px 18px 8px 18px !important; border-radius: 22px 22px 0 0 !important;
    border-bottom: 1px solid var(--line) !important; box-shadow: 0 6px 14px -4px var(--shadow) !important;}
#panel [role="tablist"] {background: transparent !important; border-bottom: none !important;}
#panel .tabitem {position: relative; z-index: 1;}
/* 發生錯誤時隱藏元件內全黑「錯誤」遮罩，只保留右上角單一小彈出視窗 */
#chat-col .wrap:has(.error), #panel .wrap:has(.error),
#chat-col [data-testid="status-tracker"]:has(.error), #panel [data-testid="status-tracker"]:has(.error),
#chat-col .status-tracker:has(.error), #panel .status-tracker:has(.error) {
    display: none !important; background: transparent !important;}
.toast-wrap {z-index: 9999 !important; max-width: 360px !important;}
.toast-wrap .toast-body {border-radius: 16px !important; box-shadow: 0 8px 24px rgba(0,0,0,.28) !important;
    font-size: .9rem !important; padding: 10px 14px !important;}
.toast-wrap .toast-body:not(:first-child) {display: none !important;}
"""
CSS += WARM_CSS + BOARD_CSS
CSS += """
#panel {padding-top: 0 !important;}
#panel .tabs {margin-top: 0 !important; padding-top: 0 !important;}
#panel .tab-wrapper, #panel > .tabs > div:has(> [role="tablist"]) {
    position: sticky !important; top: 0 !important; z-index: 9999 !important;
    margin: 0 -18px !important; padding: 16px 18px 10px !important; border-radius: 0 !important;
    background: var(--field) !important; opacity: 1 !important; backdrop-filter: none !important;
    box-shadow: 0 -40px 0 0 var(--field) !important; border-bottom: 1px solid var(--line) !important;}
#panel .tab-wrapper [role="tablist"], #panel .tab-container {background: var(--field) !important; opacity: 1 !important;}
#panel .tabitem {position: relative; z-index: 0;}
/* 1. 吉祥物不擋對話：容器不吃點擊、縮成吉祥物大小，對話列疊在吉祥物上方 */
.mascot-wrap {pointer-events: none !important; width: 252px !important; height: auto !important; z-index: 1 !important;}
.mascot-wrap .mascot {pointer-events: auto;}
/* 2. 每個分頁的內容往下留空間，不貼著上方分頁列 */
#panel .tabitem, #panel [role="tabpanel"] {padding-top: 18px !important;}
/* 3. 標語不換行（✨ 留在「又開心！」右邊）、收合箭頭往下對齊標題 */
#brand {padding-right: 0 !important;}
.brand-row {padding-right: 40px;}
.brand-sub {white-space: nowrap !important; margin-top: 2px !important;}
.sidebar .toggle-button {margin-top: 12px !important;}
/* 5. 側邊欄內層一律透明；吉祥物陰影縮小，避免底部出現色塊 */
.sidebar .sidebar-content, .sidebar .sidebar-content > *, .sidebar .block, .sidebar .form, .sidebar .column,
.mascot-wrap, .mascot-wrap > * {background: transparent !important; box-shadow: none !important;}
.mascot img {filter: drop-shadow(0 3px 5px var(--shadow)) !important;}
/* 6. 新手導覽的框與說明卡要高於分頁列（z-index 9999） */
.tt-spot {z-index: 100000 !important;}
.tt-card {z-index: 100001 !important;}
/* 1+2. 左欄：對話列表只在上方區域捲動，下方固定留給吉祥物；吉祥物的話放在吉祥物右邊 */
.sidebar .sidebar-content {display: flex !important; flex-direction: column !important; flex: 1 1 0 !important;
    min-height: 0 !important; overflow: hidden !important; box-sizing: border-box !important; padding-bottom: 104px !important;}
#hist-list {flex: 1 1 auto !important; min-height: 60px !important; max-height: calc(100vh - 345px) !important; overflow-y: auto !important; overflow-x: hidden !important;
    scrollbar-width: thin; padding: 2px 4px 8px 0 !important; background: transparent !important; border: none !important; box-shadow: none !important;}
#hist-list > * {flex-shrink: 0 !important;}
.mascot {display: flex !important; align-items: flex-end; gap: 10px; width: 252px !important;}
.mascot img {flex: 0 0 84px; order: 1;}
.mascot-say {order: 2; position: static !important; margin: 0 0 18px 0 !important; max-width: 150px !important; transform-origin: 0 100% !important;}
"""

MASCOT_B64 = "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"
BROOM_B64 = "UklGRjAVAABXRUJQVlA4WAoAAAAQAAAAgQAAiwAAQUxQSJIKAAABsGwBYNs4DsHqKZS7xd2UW659xpabmJ5IHjl9nPoD9dSny9u/Ird4mOaqSc9omyb9B3LKezNLuo7FdWEF3yM6SD1fI0KibatVXZH2XjwJ2FoDm4d+gDIxA1CG8sweAKiajg1NfWazQLdmbGLMWPpk/qc7JzsLF3q9Cwudk44+iRKGedTd8G5cvVEeeRvuUdNQwISRYjbbS8Mg3A/Lo2C41G6aijpZnGEea784DOIiL8qjOBi+6B7TJ2qVivjl1+/EUZakaZJF8Z3Xl13HmhwWKLpxzH3x9ZKHBTZgEQXDjZMzQFPApPCW4668fjdOIDFyGMW+17GBroAJ4dXG6ctDnCf/SYvx9YsNZXJIsTueH0cwp1GS71/tTRBZprO4FRYp4x84YdR010bjPOU9mAyNyAL5EbJAVEpuE0smROPy63cTKo9sYeSXiqaRognggX26PwwiOgeLDD76+7rrmIo6IRq7pUYmpTDcWjyhS/isDkgSKIbRpGhkaV2wlQmZN0uNO2HOpLQIb37xkCqBVA0hycrnW33CE9MpigNCekKscJAkJE/3h6ck+ENgTNvlmDZA/ebT5K4UTABwNIkjSVD1POSxQS+2j+m6KKcB+/TK5tWrmyunbWSvqp5nnmK09vGmpQAZd86V3QcPdq90sN1a7TyHxsFi05RBRnNx8G6avjtYbBol1coGJYF34aD431NVTAf50Tgej9Ywq12n+djf7rcaakmi8zOnNoZ+XBSxT+7XKhCZwPwn39/QgIR7t+PdTpKiSCjeu07z3/jgqZaji/5jqIe+eBPdOaTdNhRQDSIbcM3f8b7gfveHH7WAJnzdFq7u54govqsiRMY1/0a/7X7vBx89IEIAqABHlDCFEPPfjmkBFYBaILK8nHeff/9H5sQPrKa7/vdHMIMQxzDIblWFyLhs0AnjgGlpQASJaJplHm+/gF03wna/0D5uWpqGUIp8RMb2xb6HLKuM6NpdHt5N0wIbaXp3uOw2TQVUgci4fHH/tA10VQUCSMQwG3bTfel10n7gEfbrL7lNu2EamirPCp8Q8sXCJ2ye7iyuDe/FCS26TeJ7w7XFzummrgDJiIzTF4v5FlWfLVf0vcGOnxaMkfo7A6/vnrBndVChFc7HozVsLwmtcE53yxVBGEYp68ZJozAMygXd046hAElW+DaPFcbsiQABRVOm5lc2B6OAieUoaoLRrV8uz3NHN4AyVECzwnwaRUhXZjubu+OHcZJlkMlAmGVJPA73Njs2KFl5VphDY0MVpMbCtf08KbgHhFHke5+3lZLY8rQsrUG1YvyYVIh61x6kESwghFyUw8e7f1mdm1YEEYJKWLFEQKOg/ex6fvQUfcZ1gGW9VrCrx7bdum7gWdpGwz6EWTEuNIJplICGTq7/7R3MfvItiYPtF92jusaL5091ehd6vYu9L/YW15EV4/FDuEZxL9Ze2g7CMc/iLBpzZT+xFaX8oUbT7aMs7fUbN27d2PoH24pBDF/JQdqafsTte1ujIGX7kdQfbXl99wjKAPNEM19cwKzXfjgeh+V4xLJiROa037JVXYoNc1qkLczo++c+5g0cnZ2jt+0TH9/wbl4trzfzajHRyM6aKyt7rFk2zR9A2v55/aWPN+0GuxKgOy3ku4LxfvgoSlJiZDm6czis8AnDUORhCtwn3k8z6v7BPClPjr7vbe0EnPJsK9yVhjAB0Ci4ANkymh+xDiBkxJWjD+NSPssgdRQFLxqRi2ws5+Pr/3gEswLCIqXsH84cPSyER5bek5I9Z9u2A5azOMA8CkLV+P4BKmeOPuO73mwr7B6TH3Hqit27/rAoiZZt48/Ri0pkxaN/Xf7U89LrByrAIqUxohSS+4c/Ry9KaRH+fvE5y+Tnxfzz1X0Up/Bk21TAytHXlsDBizfo0WJJvDn6qg+E/fPtJEqTpxG7AoLtDw4EXs0SUf88fXJjGER5HvnbRNaAbiPoOfoqFUnInKyPHoT7wfZSm/5Tq4ZtNz9O2kleErCE0iPeE5du/G8H1USP6BoHjr+fCPMysbEIYp/p/uLW2le6WI6DdiL79PrmYOQLc5weUTqpYPr0j37qHrNtS2OeaHe8jzCDVMrDHTILJpl1PvoRh3rnk17i92GRFJJHXlkWDBjT05auaYB5op2HaQyhXIIVZsHYSKwh+URcVQT5BDRNBTRed0538BNBWAFVXkkBgILEpJ6It5ok/zfmQGJjmSeqS0UNAEpGi0RiUkcdqop03qUgsWoIx5hd2RgVUGJR08ZiUBZfifANnuqyvKihhWW0cCRWIcFSGCPJ8pRYdIvIaFX9T0+KV+SMRde3b2MZrdqQdHmOWLQOB3LlKbFoSu69+i+RJV+9IunylFiUpHpbQqDPzMqRr4s34M5BccnzrajaI4pmcm9ekyVfJ1TAQp6bu+EDWfLVIiPRTC6UaHGrQ4fimdzkqSz5KhGyhAg1qSefQTJKEI9Q17f9pzCXR1VESnJq7DtjWE9pSZlcoOg6rSpWw/l+C+vfkFsTqqcdlpCroHQM1e0zWgZMbm2wrnaYjn/kdIvU0Q7LrBHDvGaeIGXZYYT+UGZaZp28BohEQsaAnSHFIqI0y2smbSkq9cmBRoPxzABHlhhTiKPCeiIS3ZnrduccnVshERmP9x89yWAdpYGCYv9Vz1tFzwzwChDPFvxu8HdUMamXNO3K/sX3/7LUFuikwFHixe+89u8nMKubNAD43bUXRXuo7mqapD3iqZsd+0Dvtf8+hmm9pGk7LCrHndeXhVhNmf7oz7b+/yjPaiUNADD1g63LyMqUIw5eF2ABMDX75Mqf9qIir5u0odifxywtLGAc3xViAcIoy8O7cQxhnaQ161DjPZR+CEiyhsLJavrh8y9guZL6SAOUA+xe2hiFOU4ky40WAF5Bw9h6YHOskt3ue4ORT3T2ECyzhs9RRcTYemBzrJq/vB2Mw4R4doJgh6jiIYOtMGtGweYamJlb+eseE3/nRbT3l9W5GUXjFTApbB2wuQ7sz1/xo6dpBpn9LO94nxfAzoBRTa1qPkDYnJ9glj2NfAoJsEPEVjYfkNic9wCWB3/lPODKIadIZTXz+C7nW5In4TjYFu0LoufRK5tv4ticRxEsEn808PptavWM30MTHXoxUlnBPAWR0Cwh3kmQwXC0camL+kmAlHqK+xKmsqJ54jdjeQOiK+g9jUOWJi2fLqBSXs8L6RHxvmXsL4P1lcnqBjEpKquZp+5pvdHqo/7vnIhhGzoVG8lUSS6ooucFYNHgKMzSNAtHaxI7XgEADJVVVpgBwLtWYUrEsFSMLFdlnPBmmHg7APmiwaflYHUFyVYZcOcVeDsAuaJBHCH3T1dR96R0io3DmCPLzNsJy9dzR0YJ9D4EiSopnWI8MQxvJyxfNHjEXd3cXHWPVPc8iN5sdVnVBrZ4DsW6DAAZLXJx8jrF7EZTsAsPIit8WaQTVsMiZh4bXFHViXYnUkcS3yV6SOv65gZaNybtTmTzr3N33IhlTmpwJyZpOYhnuBnYv9YLdPadSPHERPwj9pNXywv2ptKe5QeT8SYPnv7c65T3GdT73RZiPcq9ct1kvNNBqE+bfK/FM/HNJrz9+s/895sogDoqIgVWUDggeAoAADAvAJ0BKoIAjAA+PRqLQyIhoRjqVIwgA8SgDMGklc3rLm54lPcv2Dy5eH3Wnm2eRfvnO0/Uno/dQ6kIfWAr5HGnzm/G/bTmm9WeKj8P/tuGv5O6iP5B/P/85wJoA943UV6Ankrf5PnG/N/9Nv6fQd/SBJ85IN3l0ZgTwzz08QEku1wsCxQPFd4odGC5Dq9tCQGY1WEpl1sydentTLQ/YYhNod2+cCLAnBrDq7BMf54U45+N00o9a3ZOoyy7oTCyd8zwjVAcUfb825kroi57WWhbOrASieLOwG80yEycepfheCtBZH583QZ7pgLoy1kHUmriu7s8nnksHrEDIVmo9kc6P5meMrvkaqk5RW0IAIe1zHG7S1zrVD/O2VdFwJRhcq5Qn7KzI/1+/LTmfKWrTQkYSipbheauss6FhVNhEspG2p2OJkMkgkudi0cJMXFgQVY58X9Bhv0kr/b0jCkcSMBblxiig2l53edbBMF6vtqM8mgovV4o+RGJBh1Y33uOHfaAAP7+Sr+qqiAF96em4+OJQNVb4rib26NutUQDz7vcTOQPz1k83kHUfhOuEm6WNTEgz+GfA6/XDZMbps4MoaZolyiPYeuBIo+L3Rp+fehZEq/IqBTkM/gw2qP05pQxsWR9e358wyJ9gD+GH6hiLMW6IKkFS9Gy77ou43CXiXAQAl0QDeUzT777BehLkfx4VuqcDzUNrdpf2LVmgebmnahnGwA5fMCfyGrMJuBwb58QRUEX9haNnpBkPi3/ivFWVKUXxsZdvmwf95Mfel4WHXCMdbeBl6uaz7WhmaqsI9RRfpllXxXdl2QQ9fuH+HDLZxW6ub8M8bj/oI5p3nj02Rb/f3fM6wEteK5Kfp2xiEr3fpBhX1z0LJfi3fioHjYwzf4/yipqeYi1FfvUEkme3DJUcmjkQQaiERyza7eoHJDOfyMfGHD/VsfI5AppARg3JE/TY3Vd09j9HhxeS/ua0s6epa5qsnchEXnftihZ2aNxz12iKKF2e+HgG7NEquvJvXL39767Am1EkiqeCC6641SWLVIJwHzV9I2tDqQ4Glny4tkl9i0kTivBoCoMgUSS8l/04yFtEefZa10/LMczg/WyLVswj5SaZjIciK23N+wjkN971thh7u/i4Pf4hYUiVxsLwnGpp0/j0UtebvaGdfTyCl2d+jgEhKghyqz2zHJSuKn/NWakWCeDSbKvxCSYMJ2cVKdt7jz1URxol/H4F9qxte/yeQfABQh60aQkzYyRqDuV8F5/6tx9Y2JNwJDLb0WZ3ZQvSqc0bka+Rud5jKDmd238oc6rqlCfZ4AIRMu8JnTmWB71bDAAYsQ7nSspxMUlwFRyejObtD1+ucdaLe/2qSA/tqwnryWT/oUe+J3In0Pqs98EpBtCDBJOdHc2vjK/CArHr574njgejxrZOp4GxE8xjMSwH+wciUzeR3shznQth9DyVtDZ75jh4gZCx26CzR1RiPKdNyKxc8ZZIP6ipXc8060kwHtwQfxVLLrNvCs3QZXqhoOP6zSiIU9f/V8L39pZFvU2cj5e9woIiE3vDiX+EA4VPsrJM5uqbDryB63i1LG1mjMslokyeCLjd3zfAtAApA9CdIPLC1Kpk2HYMs+Il+vs8OtZpyXiTc6NMbB3s+aBWx0lOvHWUNXvFCAWFmccmL3/9aMg+ktGIfFqDu4sVZUw1u4BVxTSIM/vuoFDbQJE4pcVEJnVo4PZcP80RSkP4NAE6gwk9YqBT7zQMFWkhrEcqbA5ZVHtL3lkY4o/vIm4Jr56NO8paI0iNHHAqKLZlQMySQstFdmnlvUCIZIqzZgcB/7kfpokp46FWDOjJ8VPoG+vLHH/YMKbHo3sx+C91hlq3s76WeYOoFTfVp/x5uvd/sgUm9BseYlHe7CdL8AL6LJKohuaTjJ85IkcgkWuzOrOWGiCAxdWxHOamhdKfDsRrYVq5Vj9uKFW8e/T/p5sUneintLl6I0KNaR+BhFF7HoECN2/XsAC5oeeaFVVv/p4dgmZUBeG2gQlP0addG3LciDrPT+lhah7l9Pq+c/B/fSgKHXOWNC2bDsknzv2LySbh2yn3e9f2QHqmlaFZ+0kKtJ7iz0nuRiITufBXpELVMKldyZSj4Ib9iJSWqAzV46wVqBd9ep+19myOsuxY5ceY+grg64Ew4NFY15v0s6AH9hkEXLWJXi5GD8agqfo3a2mJdSUITtc4YxrJ7eJwtvhyBM3Zv2LjxBR5t2rqZj/p6ff7jvjmpmvmDRFVYwuj/madIyRYHyTsRqf9RGZ21cnUUupO6fSzek2mND5cA/EVkJbhl/R752x19a5CQy0l6lYPWMNq9zKRWIzQCDE6grBksxB1gVF/V87afzZlY2zy7Qv8fpvJ2YuLHk2fldDR9/BuALs5Bitg0F0bp4GU4x1cPCOrY7Ru1QPGw9eDmnf2A4iMzdp1eDlQSJKuhGyA3xePx+8dCu9rlFL7EE8jgFuqY/vY1UhT56n2PoL+TqKpVN2UrSpgOPHtHhsgcyxuvqvXV9hW1zKlSaj/+QyASSih+oDkO6F0E9RH9ilcpHC12sNFqaWKqMNJ8ux9aH6T6SEXON1WP48cT0kRyqTR7guMH1vz8P/rGwA/GnTuB1fYUqhxkpbKmoL1RylyYjOwWXseVU1Qep5g2Sw2G/0Sppmre41FsfzWe60SFzkmNiNHgiO+akpymvsnnuj7BLn2XTkopgBXnR0+yWtJN75aBi3lw8nDHKjVs7j+zKoLZZs15yMc/4YuwvWR3mAuMlCfvxroQs925cIV+av8rUZRv1aSztqvbpH3ub33G9O7wwFFmX+YvIHOq4K2R2LkK9Cnc3hIAe1gBnLIcvhAVDo0CP0xwDmTTLamAh0sVYP7mrMhgu9LicDI6xh6d3lc0M17RdIgEXSYLkqJFzPDCaxyspJllVozCa+x8akW1eBUzZPZPA1IP9vTBCtvCTYzAa/FBoMYI33niUNE0SRBHPg4xwvKbYPtPIgYJ8ZvUW+rHYv9j0zhQ3e83OJAzrHgGfeVUSH0n5p1rr58/+wVJCjEwbjKqTa4Nxh9lZsNyQyy13S2HuaAb6GRSqaYWEljw5WzI5WDRAWV0EySu/vDDoVif6hYqXbhIIQvnEvjydBH98gWW4fF4y9SSXd/9ImBx0OL0cRneGtXThc9WLC7FMWAC52IX3JfB8ADSSBDB/swEPJC4eF/pdEQSKAo5A7z4QhjYVMuBv4RKru9XeTXpgosHaQtxCrf1u1OWtKexCWllNSlN5Occd1Pjhzb/nRNHadbIwKrGcFxVR8lsvBmSP0LtcjMOlxIN5oQvwt4AT9Y+81MM4E34bttALHOVOVs3QXqnVLQsgXW/aZGIb6ZANI7zDyLV1gbdkEvzFkIOu8Jz/4Vi8P8RbrAFJIrieWiBUYz38zeR/8sFcqxIUQqvkgTneLL6/6akVr7X1r+QTW3HHrgJTY0L2kZV6zaz+1rZMXOBaIr39J7RcJJRHiCaNLv7FZp3P6mB0sRq0jb7eWxH/+KOrGlUVfQdUFFT7HM2J78mzhXYzJTdMD2sFdl/wyusVIAAA="


MASCOT_B64 = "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"
BROOM_B64 = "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"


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
        return "尚無計畫。確認辨識結果後，AI 會產生整理步驟。"
    out = [f"**計畫 v{p['plan_version']}**　{esc(p.get('change_reason'))}"]
    confirmations = set(p.get("pending_confirmations") or [])
    grouped = set()
    for assignment in p["assignments"]:
        if assignment.get("fit_status") != "unknown":
            continue
        region = find(S, "region", assignment["region_id"])
        item = find(S, "item", assignment["item_id"])
        if not region or not item:
            continue
        grouped.add(region["name"])
        confirmations.discard(f"請確認「{item['name']}」在「{region['name']}」的可用容量與實際尺寸；目前不能確定放得下。")
    if grouped or confirmations:
        out += ["", "**待確認**"]
        out += [f"- 請確認「{esc(region)}」的可用容量。" for region in sorted(grouped)]
        out += [f"- {esc(text)}" for text in dict.fromkeys(p.get("pending_confirmations") or []) if text in confirmations]
    return "\n".join(out)


LEGACY_REGION_REASON = "符合所有硬限制，依位置偏好優先，再優先沿用觀察區域以減少搬動。"


def plan_table_md(S):
    plan = S["plan"]
    if not plan:
        return ""
    name = names(S)
    placements = {(p["item_id"], p["region_id"]): p for p in plan.get("placements", [])}
    out = ["| 物品 | 配置 | 理由 | 容量 |", "|---|---|---|---|"]
    for assignment in plan["assignments"]:
        item_id, region_id = assignment["item_id"], assignment["region_id"]
        location = name(region_id)
        reason = assignment.get("reason") or ""
        if reason == "依目前可用區域安排。" or reason.startswith(LEGACY_REGION_REASON):
            reason = ""
        placement = placements.get((item_id, region_id))
        if placement:
            row, column = placement["row"], placement["column"]
            location += f" · {CELL_NAMES[row][column]}"
            basis = placement.get("basis")
            if basis == "manual":
                reason = "依你在平面圖調整的位置。" + reason
            elif basis == "daily_access" and row == 2:
                reason += "每天用，放在靠近你的一側方便拿。"
            elif basis == "rare_storage" and row == 0:
                reason += "較少使用，安排在後側。"
        fit_status = assignment.get("fit_status", "unknown")
        out.append(f"| {name(item_id)} | {location} | {esc(reason or '—')} | {FIT.get(fit_status, esc(fit_status))} |")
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


def todo_btn_label(S, sel):
    steps = (S.get("plan") or {}).get("steps") or []
    all_ids = {s["step_id"] for s in steps}
    if all_ids and all_ids.issubset(set(sel or [])):
        return "☐ 一鍵全部取消"
    return "☑ 一鍵全選"


def render(S):
    steps = (S["plan"] or {}).get("steps", [])
    choices = [(f"{i}. {s['instruction']}", s["step_id"]) for i, s in enumerate(steps, 1)]
    done = [s["step_id"] for s in steps if s["status"] == "completed"]
    return (plan_info_md(S), gr.update(choices=choices, value=done), remind_md(S, done),
            gr.update(value=todo_btn_label(S, done)), plan_table_md(S), meta_md(S), str(S["ver"]))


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
    return (f"\n\n<div class='tip'>💡 用自己的話說就好，名稱簡寫我會幫你對應（例如「{a}不要放{r1}」、「{a}每天用」）。"
            "如果沒有特別要求，回「沒問題」就會照你勾選的「常用」繼續。</div>\n\n"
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
    """回傳 (可顯示的照片路徑, 無法還原的張數)。先找本機備份，找不到再向後端下載。"""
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
    if any(isinstance(m.get("content"), dict)
           and not os.path.exists(m["content"].get("path", "")) for m in chat):
        return None  # 由伺服器訊息及重新下載的照片重建對話。
    return chat


def reload_session(S):
    r = call(S, "reload", "GET", f"/sessions/{S['sid']}")
    S["scene"] = r.get("scene")
    S["scene_confirmed"] = bool((r.get("scene") or {}).get("confirmed"))
    S["orig_conf"] = confirm_ids(S["scene"]) if S["scene"] and not S["scene_confirmed"] else []
    S["plan"] = r.get("current_plan")
    S["qs"] = list(r.get("pending_questions") or [])
    S["plan_started"] = bool(S["plan"] or S["qs"])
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
        say(S, "assistant", f"（有 {missing} 張照片暫時無法還原。）")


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
        result = call(S, "plan", "POST", f"/sessions/{S['sid']}/plans",
                      {"expected_revision": S["revision"], "user_message": msg})
    else:
        result = call(S, "message", "POST", f"/sessions/{S['sid']}/messages",
                      {"expected_revision": S["revision"], "user_message": text})
    if result["status"] == "failed" and (result.get("error") or {}).get("retryable"):
        S["keep_text"] = text
    return apply_agent(S, result)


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
    return (S, S["chat"], box, gr.Tabs(selected=goto) if goto else gr.update(),
            *render(S), S["history"], *quick_updates(S), layout_model(S))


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
        except Exception as e:  # 未預期錯誤：顯示在對話中，不讓輸出元件卡在「錯誤」狀態
            say(S, "assistant", f"⚠️ 發生未預期的問題（{type(e).__name__}），請再試一次。")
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
    review = sc["items"] + [r for r in sc["regions"] if r["availability"] != "unknown"]
    bad = [esc(x["name"]) for x in review if x["needs_confirmation"]]
    if bad:
        gr.Warning(f"還有 {len(bad)} 項沒勾「已確認」")
        raise Notice(f"⚠️ 請先檢查並確認這些項目：{'、'.join(bad)}。區域的可用狀態可以保留未知。")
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
    return remind_md(S, sel), gr.update(value=todo_btn_label(S, sel))


def h_select_all(S, sel):
    steps = (S.get("plan") or {}).get("steps") or []
    if not steps:
        return gr.update(), remind_md(S, sel), gr.update(value="☑ 一鍵全選")
    all_ids = [s["step_id"] for s in steps]
    completed = [s["step_id"] for s in steps if s["status"] == "completed"]
    new_sel = completed if set(all_ids).issubset(set(sel or [])) else all_ids
    return gr.update(value=new_sel), remind_md(S, new_sel), gr.update(value=todo_btn_label(S, new_sel))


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


def h_add_item(S, new_name, new_region):
    if m := need(S, True):
        raise Notice(m)
    s = (new_name or "").strip()
    if not s:
        raise Notice("⚠️ 物品名稱不能空白。")
    if len(s) > 30:
        raise Notice("⚠️ 物品名稱太長（上限 30 字）。")
    if any(x["name"] == s for x in S["scene"]["items"]):
        raise Notice(f"⚠️ 已經有叫「{s}」的物品，請換個名稱。")
    r = call(S, "additem", "POST", f"/sessions/{S['sid']}/items",
             {"expected_revision": S["revision"], "name": s, "region_id": new_region or None})
    S["scene"]["items"].append(r["item"])
    if r.get("location"):
        S["locations"][r["item"]["item_id"]] = r["location"]
    loc_msg = f"，並記錄位置在 {names(S)(new_region)}" if new_region else ""
    return f"✅ 已新增物品「{esc(s)}」{loc_msg}。"


def h_save_layout(S, event: gr.EventData):
    before = sig(S)
    S["layout_attempt"] = S.get("layout_attempt", 0) + 1
    S["layout_saved"] = False
    try:
        draft = event.draft
        if draft["session_id"] != S["sid"]:
            raise Notice("對話已切換，請重新選擇要調整的區域。")
        body = {"expected_revision": draft["revision"], "plan_version": draft["plan_version"],
                "region_id": draft["region_id"], "placements": draft["placements"]}
        result = call(S, "layout", "PATCH", f"/sessions/{S['sid']}/plans/layout", body)
        S["plan"] = result["plan"]
        S["layout_saved"] = True
        S["layout_notice"] = "配置已儲存，待辦清單已更新。"
    except ApiError as err:
        if err.code in ("REVISION_CONFLICT", "PLAN_VERSION_CONFLICT"):
            try:
                reload_session(S)
                S["layout_notice"] = "已載入最新配置，請重新套用本次變更。"
            except ApiError:
                S["layout_notice"] = "配置已有更新，請重新開啟對話後再試。"
        else:
            S["layout_notice"] = err.message
    except (AttributeError, KeyError, TypeError, Notice) as err:
        S["layout_notice"] = str(err) if isinstance(err, Notice) else "配置格式不正確，請重新操作。"
    return finish(S, before, gr.update())


def h_delete_item(S, iid):
    if m := need(S, True):
        raise Notice(m)
    it = find(S, "item", iid)
    if it is None:
        raise Notice("找不到該物品。")
    old_name = it["name"]
    call(S, "delitem", "POST", f"/sessions/{S['sid']}/items/{iid}/delete",
         {"expected_revision": S["revision"]})
    reload_session(S)
    return f"🗑 已刪除物品「{esc(old_name)}」。"


def h_save_item(S, iid, new_name, new_region):
    if m := need(S, True):
        raise Notice(m)
    it, cur = find(S, "item", iid), S["locations"].get(iid)
    name, warn = check_name(S, "item", iid, new_name)
    if warn:
        raise Notice(f"⚠️ {warn}")
    msgs = []
    if new_region and (not cur or cur["region_id"] != new_region):
        reg = find(S, "region", new_region)
        if reg and reg["availability"] == "unavailable":
            raise Notice(f"⚠️ 「{esc(reg['name'])}」已標示為不可用，請改選其他區域。")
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
        reload_session(S)
        it = find(S, "item", iid)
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
        t = "⚠️ 可用狀態未知。可以先保留，規劃需要使用此區域時會請你確認。"
    else:
        t = "⚠️ 這項還沒勾「已確認」，請檢查後勾選。"
    return f"<div class='warn'>{t}</div>"


def warn_update(kind, x):
    t = warn_text(kind, x)
    return gr.update(value=t, visible=bool(t))


_WARN_T = {}


def warn_once(msg):
    """同一則警告 2 秒內只跳一次（Dropdown 的 input 事件偶爾會連發兩次）。"""
    now = time.time()
    if now - _WARN_T.get(msg, 0) > 2:
        gr.Warning(msg)
    _WARN_T[msg] = now


def blocking_items(S, rid, v):
    """要把區域 rid 設成不可用時，回傳仍選用該區域的物品名稱。"""
    if AVAIL_REV.get(v) != "unavailable":
        return []
    return [i["name"] for i in S["scene"]["items"] if i.get("observed_region_id") == rid]


def region_row(S, r, locked):
    """回傳名稱欄位；名稱的即時檢查由 scene_panel 統一註冊（需要同步更新物品的下拉選單）。"""
    rid = r["region_id"]
    with gr.Row(elem_classes="scene-top-row"):
        nm = gr.Textbox(value=r["name"], label="區域名稱", scale=3, max_lines=1, interactive=not locked)
        av = gr.Dropdown(AVAIL_CH, value=AVAIL.get(r["availability"], "未知"), label="可用狀態", scale=2,
                         interactive=not locked, filterable=False)
        if not locked:
            rm = gr.Button("🗑 刪除", size="sm", scale=0, min_width=84, elem_classes="rm-btn")
    with gr.Row():
        ok = gr.Checkbox(value=not r["needs_confirmation"], label="已確認", elem_classes="badge-ok",
                         interactive=not locked, scale=1, min_width=100)
    wn = gr.Markdown(warn_text("region", r), visible=bool(warn_text("region", r))) if not locked else None
    with gr.Row():
        boxes = [gr.Textbox(value=fmt((r.get("dimensions") or {}).get(key)), label=f"{lab} (cm)", placeholder="未知",
                            max_lines=1, interactive=not locked, scale=1) for key, lab in DIMS]

    def on_avail(S, v, rid=rid):
        reg = find(S, "region", rid)
        if reg is None:
            return gr.update(), gr.update(), gr.update()
        if used := blocking_items(S, rid, v):
            warn_once(f"「{reg['name']}」已被「{'、'.join(used)}」選用，不能設為不可用。請先把這些物品改到其他區域。")
            return gr.update(), warn_update("region", reg), gr.update(value=AVAIL[reg["availability"]])
        reg["availability"] = AVAIL_REV[v]
        if reg["availability"] == "unknown":  # scene.py：未知狀態必須標示需確認
            reg["needs_confirmation"] = True
            return gr.update(value=False), warn_update("region", reg), gr.update()
        return gr.update(), warn_update("region", reg), gr.update()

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
            gr.Warning("可以保留「未知」。確定可用狀態後，再選「可用」或「不可用」並勾選。")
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
        av.input(on_avail, [state, av], [ok, wn, av], show_progress="hidden")
        ok.input(on_ok, [state, ok], [ok, wn], show_progress="hidden")
        rm.click(None, None, None, js=BLUR_JS)
        rm.click(on_del, [state], [state, ver], show_progress="hidden")
    for box, (key, lab) in zip(boxes, DIMS):
        fn = lambda S, t, rid=rid, key=key, lab=lab: on_dim(S, t, rid, key, lab)
        box.blur(fn, [state, box], box, show_progress="hidden")
        box.submit(fn, [state, box], box, show_progress="hidden")
    nm.av = av  # 讓 scene_panel 能在可用狀態改變時同步物品下拉
    return nm


def obs_choices(S, it):
    """物品位置下拉：隱藏不可用區域（該物品目前選的區域仍保留，避免值消失）。"""
    cur = it.get("observed_region_id")
    return [(r["name"], r["region_id"]) for r in S["scene"]["regions"]
            if r["availability"] != "unavailable" or r["region_id"] == cur]


def item_row(S, it, locked):
    iid = it["item_id"]
    regs = obs_choices(S, it)
    with gr.Row(elem_classes="scene-top-row"):
        nm = gr.Textbox(value=it["name"], label="物品名稱", scale=3, max_lines=1, interactive=not locked)
        ob = gr.Dropdown(regs, value=it.get("observed_region_id"), label="照片中的位置", scale=3,
                         interactive=not locked, filterable=False)
        if not locked:
            rm = gr.Button("🗑 刪除", size="sm", scale=0, min_width=84, elem_classes="rm-btn")
    with gr.Row():
        fav = gr.Checkbox(value=bool(S["usage"].get(iid)), label="常用（經常拿取）", interactive=True, scale=1, elem_classes="badge-fav",
                          min_width=140)  # 確認後仍可調整，改完按下方按鈕更新計畫
        ok = gr.Checkbox(value=not it["needs_confirmation"], label="已確認", elem_classes="badge-ok",
                         interactive=not locked, scale=1, min_width=100)
    wn = gr.Markdown(warn_text("item", it), visible=bool(warn_text("item", it))) if not locked else None
    if it.get("observation"):
        tag = "備註" if it["observation"] == MANUAL else "AI 觀察"
        gr.Markdown(f"<div class='obs'>🔍 {tag}：{esc(it['observation'])}</div>")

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

def card(fn, *a):
    with gr.Column(elem_classes="tidy-card"):
        return fn(*a)


with gr.Blocks(title="Help me tidy") as demo:
    state = gr.State(new_state())
    history = gr.BrowserState([], storage_key="tidy_history", secret="help-me-tidy-demo")  # 對話紀錄存在這個瀏覽器
    ver = gr.Textbox(visible=False)
    meta = gr.Markdown(visible=False)

    with gr.Sidebar(position="left", open=True, width=280):
        gr.HTML(f"<div id='brand'><div class='brand-row'><img src='data:image/webp;base64,{BROOM_B64}' alt=''>"
                "<span class='brand-name'>Help me tidy</span></div>"
                "<div class='brand-sub'>讓整理變得簡單又開心！✨</div></div>")
        b_new = gr.Button("＋ 新對話", variant="primary", elem_id="new-btn")
        gr.Markdown("**對話紀錄**")

        with gr.Column(elem_id="hist-list"):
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

        gr.HTML(f"<div class='mascot'><div class='mascot-say'>一起整理吧！✨</div>"
                f"<img src='data:image/webp;base64,{MASCOT_B64}' alt='吉祥物'></div>", elem_classes="mascot-wrap")

    with gr.Row(equal_height=False, elem_id="main-row"):
        with gr.Column(scale=6, elem_id="chat-col"):
            chat = gr.Chatbot(height="calc(100vh - 150px)", show_label=False, elem_id="chat", placeholder=GREETING,
                          group_consecutive_messages=False)
            with gr.Column(elem_id="input-col"):
                with gr.Row(visible=False, elem_id="quick-row") as qrow:
                    with gr.Row(elem_id="quick-scroll"):
                        qb = [gr.Button("", visible=False, size="sm", elem_classes="qbtn") for _ in range(QN)]
                    q_close = gr.Button("✕", size="sm", scale=0, min_width=32, elem_id="q-close-btn")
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
                        gr.Markdown("### 辨識結果", elem_classes="panel-title")
                        gr.Markdown("✅ 已確認。物品名稱請到「物品位置」修改；「常用」仍可調整，改完按最下方按鈕更新計畫。" if locked
                                    else "檢查 AI 看到的內容，錯的直接改，辨識漏掉或多出來的可以新增／刪除，改完即時生效。")
                        if sc.get("questions") and not locked:
                            gr.Markdown("**AI 想請你確認**\n" + "\n".join(f"- {esc(q['text'])}" for q in sc["questions"]))
                        gr.Markdown("#### 收納區域")
                        rboxes = [card(region_row, S, r, locked) for r in sc["regions"]]
                        if not locked:
                            ar = gr.Button("＋ 新增區域", size="sm")
                            ar.click(None, None, None, js=BLUR_JS)
                            ar.click(lambda S: add_entity(S, "region"), [state], [state, ver], show_progress="hidden")
                        gr.Markdown("#### 物品")
                        idds = [card(item_row, S, it, locked) for it in sc["items"]]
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
                                return (v, *[gr.update(choices=obs_choices(S, i)) for i in S["scene"]["items"]])  # 只更新下拉，不重繪表單
                            rbox.blur(on_rname, [state, rbox], [rbox, *idds], show_progress="hidden")
                            rbox.submit(on_rname, [state, rbox], [rbox, *idds], show_progress="hidden")
                            if not locked:
                                def on_av_choices(S, v, rid=r["region_id"]):
                                    reg = find(S, "region", rid)
                                    if reg is not None and not blocking_items(S, rid, v):
                                        reg["availability"] = AVAIL_REV[v]
                                    return [gr.update(choices=obs_choices(S, i)) for i in S["scene"]["items"]]
                                rbox.av.input(on_av_choices, [state, rbox.av], idds, show_progress="hidden")
                        if not locked:
                            b = gr.Button("確認辨識並產生計畫", variant="primary", elem_id="confirm-btn")
                            b.click(None, None, None, js=BLUR_JS)
                            b.click(panel(h_confirm), [state], common, trigger_mode="once")
                        else:
                            b2 = gr.Button("套用常用變更並更新計畫", variant="primary", elem_id="confirm-btn")
                            b2.click(None, None, None, js=BLUR_JS)
                            b2.click(panel(h_usage_update), [state], common, trigger_mode="once")
                with gr.Tab("待辦清單", id="todo"):
                    plan_info = gr.Markdown("尚無計畫。確認辨識結果後，AI 會產生整理步驟。")
                    with gr.Accordion("平面配置", open=False):
                        layout_board = gr.HTML('{"regions":[]}', elem_id="layout-board",
                                               html_template='<div class="tidy-layout"></div>',
                                               js_on_load=BOARD_JS)
                    with gr.Row(elem_id="todo-hdr"):
                        gr.Markdown("整理步驟（整理好一項就勾一項，可以跳著勾）", elem_id="todo-title")
                        b_all = gr.Button("☑ 一鍵全選", size="sm", scale=0, min_width=0, elem_id="todo-all-btn")
                    todo = gr.CheckboxGroup(choices=[], show_label=False, elem_id="todo")
                    remind = gr.Markdown()
                    b_done = gr.Button("我已把勾選的物品移到指定位置，確認完成", variant="primary", elem_id="b-done")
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
                            gr.Markdown("確認辨識結果後，可以在這裡新增、刪除或修改物品名稱與位置。")
                            return
                        for it in sc["items"]:
                            loc = S["locations"].get(it["item_id"])
                            regs = [(r["name"], r["region_id"]) for r in sc["regions"]
                                    if r["availability"] != "unavailable"
                                    or (loc and loc["region_id"] == r["region_id"])]
                            with gr.Row(elem_classes="loc-item-row"):
                                with gr.Column(elem_classes=["tidy-card", "loc-fields-card"], scale=1, min_width=0):
                                    with gr.Row(elem_classes="loc-fields-row"):
                                        nm = gr.Textbox(value=it["name"], label="名稱", scale=1, min_width=0, max_lines=1, interactive=True)
                                        lc = gr.Dropdown(choices=regs, value=loc["region_id"] if loc else None, scale=1, min_width=0,
                                                         interactive=True, label="目前位置" if loc else "目前位置（尚未確認）", filterable=False)
                                with gr.Column(elem_classes="loc-actions-col", scale=0, min_width=36):
                                    sv = gr.Button("💾", size="sm", min_width=36, elem_classes=["loc-circle-btn", "loc-save-btn"])
                                    dl = gr.Button("🗑", size="sm", min_width=36, elem_classes=["loc-circle-btn", "rm-btn"])
                            sv.click(None, None, None, js=BLUR_JS)
                            sv.click(panel(lambda S, n, l, iid=it["item_id"]: h_save_item(S, iid, n, l)),
                                     [state, nm, lc], common, trigger_mode="once")
                            dl.click(None, None, None, js=BLUR_JS)
                            dl.click(panel(lambda S, iid=it["item_id"]: h_delete_item(S, iid)),
                                     [state], common, trigger_mode="once")
                        gr.Markdown("#### 新增物品")
                        available_regions = [(r["name"], r["region_id"]) for r in sc["regions"]
                                             if r["availability"] != "unavailable"]
                        with gr.Row(elem_classes="loc-item-row"):
                            with gr.Column(elem_classes=["tidy-card", "loc-fields-card"], scale=1, min_width=0):
                                with gr.Row(elem_classes="loc-fields-row"):
                                    new_nm = gr.Textbox(label="物品名稱", placeholder="輸入新物品名稱", scale=1, min_width=0, max_lines=1)
                                    new_lc = gr.Dropdown(choices=available_regions, value=None, label="放置位置", scale=1, min_width=0, filterable=False)
                            with gr.Column(elem_classes="loc-actions-col", scale=0, min_width=36):
                                add_b = gr.Button("＋", size="sm", min_width=36, elem_classes=["loc-circle-btn", "loc-save-btn"])
                        add_b.click(None, None, None, js=BLUR_JS)
                        add_b.click(panel(h_add_item), [state, new_nm, new_lc], common, trigger_mode="once")

    b_help = gr.Button("?", elem_id="help-btn")

    common = [state, chat, mm, tabs, plan_info, todo, remind, b_all, plan_table, meta, ver, history, qrow, *qb, layout_board]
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
    q_close.click(lambda: gr.update(visible=False), None, qrow, show_progress="hidden")

    mm.submit(chat_send, [state, mm, *room_in], common, trigger_mode="once")
    b_done.click(panel(h_complete), [state, todo], common, trigger_mode="once")
    layout_board.click(h_save_layout, [state], common, trigger_mode="once")
    todo.input(h_todo_preview, [state, todo], [remind, b_all], show_progress="hidden")
    b_all.click(h_select_all, [state, todo], [todo, remind, b_all], show_progress="hidden")
    q.submit(h_search, [state, q], q_out)
    b_new.click(new_chat, [state], common)
    demo.load(on_load, [history, state], [state, ver])
    b_help.click(None, None, None, js="() => window.tidyTour()")
    demo.load(None, None, None, js="() => { try { if (!localStorage.getItem('tidyTourDone')) setTimeout(window.tidyTour, 900); } catch (e) { setTimeout(window.tidyTour, 900); } }")

def _ensure_favicon():
    import base64
    from io import BytesIO
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, "favicon.png")
    if not os.path.exists(path):
        Image.open(BytesIO(base64.b64decode(BROOM_B64))).save(path, "PNG")
    return path


HEAD += "<script>\n" + Path(__file__).with_name("quick_scroll.js").read_text(encoding="utf-8") + "\n</script>"


if __name__ == "__main__":
    print("API base:", BASE)
    demo.queue(default_concurrency_limit=4).launch(
        theme=gr.themes.Base(primary_hue="orange", neutral_hue="stone", font=["system-ui", "sans-serif"]),
        css=CSS, head=HEAD, allowed_paths=[CACHE_DIR], favicon_path=_ensure_favicon(),
        share=os.getenv("GRADIO_SHARE", "").lower() == "true")
