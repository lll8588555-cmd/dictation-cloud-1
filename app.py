import asyncio
import base64
import hashlib
import os
import random
import threading
from flask import Flask, jsonify, render_template_string, request, send_file

try:
    import edge_tts
except ImportError:
    edge_tts = None

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE_DIR, "tts_cache")
NOTE_FILE = os.path.join(BASE_DIR, "\u65b0\u6982\u5ff5\u5355\u8bcd\u7b14\u8bb0.txt")
WORDS_FILE = os.path.join(BASE_DIR, "words.txt")

try:
    os.makedirs(CACHE_DIR, exist_ok=True)
except Exception:
    pass

DEFAULT_BANK = [
    ("excuse", "Lesson 1", "Lesson 1"),
    ("handbag", "Lesson 1", "Lesson 1"),
    ("umbrella", "Lesson 3", "Lesson 3"),
    ("practice", "Practice", "Default"),
    ("understand", "Understand", "Default"),
]

VOICE = "en-US-JennyNeural"
_gen_lock = threading.Lock()
_state_lock = threading.Lock()

def parse_bank_file(path: str) -> list[tuple[str, str, str]]:
    items = []
    current_lesson = "General"
    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().startswith("lesson "):
                current_lesson = line
                continue
            if "|" in line:
                en, zh = [p.strip() for p in line.split("|", 1)]
                hint = f"{zh} ({current_lesson})" if current_lesson != "General" else zh
            else:
                en = line
                hint = f"NCE ({current_lesson})" if current_lesson != "General" else "Dictation"
            if en:
                items.append((en, hint, current_lesson))
    return items

def load_all_items() -> list[tuple[str, str, str]]:
    if os.path.exists(NOTE_FILE):
        try:
            items = parse_bank_file(NOTE_FILE)
            if items:
                return items
        except Exception as e:
            print("Note load error:", e)
    if os.path.exists(WORDS_FILE):
        try:
            items = parse_bank_file(WORDS_FILE)
            if items:
                return items
        except Exception as e:
            print("Words load error:", e)
    return DEFAULT_BANK.copy()

def get_source_label() -> str:
    if os.path.exists(NOTE_FILE):
        return "NCE Note TXT"
    if os.path.exists(WORDS_FILE):
        return "words.txt"
    return "Default Bank"

GAME_STATE = {
    "hearts": 3,
    "score": 0,
    "combo": 0,
    "selected_lesson": "ALL",
    "lessons": [],
    "queue": [],
    "word_count": 0,
    "current_word": "",
    "current_meaning": "",
    "status": "playing",
    "last_feedback": "",
    "last_correct": None,
    "audio_nonce": 0,
    "source_name": "Default Bank",
}

def start_new_game_state(lesson_filter: str | None = None):
    all_items = load_all_items()
    lessons = []
    for _, _, les in all_items:
        if les not in lessons:
            lessons.append(les)
    if lesson_filter is not None:
        GAME_STATE["selected_lesson"] = lesson_filter
    active_filter = GAME_STATE["selected_lesson"]
    if active_filter and active_filter != "ALL":
        pool = [(w, m) for (w, m, les) in all_items if les == active_filter]
        if not pool:
            GAME_STATE["selected_lesson"] = "ALL"
            pool = [(w, m) for (w, m, _) in all_items]
    else:
        pool = [(w, m) for (w, m, _) in all_items]
    shuffled = pool.copy()
    random.shuffle(shuffled)
    GAME_STATE["source_name"] = get_source_label()
    GAME_STATE["lessons"] = lessons
    GAME_STATE["hearts"] = 3
    GAME_STATE["score"] = 0
    GAME_STATE["combo"] = 0
    GAME_STATE["queue"] = shuffled
    GAME_STATE["word_count"] = len(shuffled)
    GAME_STATE["status"] = "playing"
    GAME_STATE["last_feedback"] = ""
    GAME_STATE["last_correct"] = None
    GAME_STATE["audio_nonce"] += 1
    if GAME_STATE["queue"]:
        GAME_STATE["current_word"], GAME_STATE["current_meaning"] = GAME_STATE["queue"][0]
    else:
        GAME_STATE["current_word"], GAME_STATE["current_meaning"] = "", ""

with _state_lock:
    start_new_game_state("ALL")

def get_cached_mp3_path(text: str, voice: str = VOICE) -> str:
    key = hashlib.md5(f"{voice}:{text}".encode("utf-8")).hexdigest()
    return os.path.join(CACHE_DIR, f"{key}.mp3")

def ensure_audio_sync(text: str, voice: str = VOICE) -> str:
    out_path = get_cached_mp3_path(text, voice)
    if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
        return out_path
    if edge_tts is None:
        raise RuntimeError("edge-tts not installed")
    with _gen_lock:
        if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            return out_path
        async def _save():
            comm = edge_tts.Communicate(text, voice)
            await comm.save(out_path)
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_save())
        finally:
            loop.close()
    return out_path

_HTML_B64 = "PCFET0NUWVBFIGh0bWw+CjxodG1sIGxhbmc9InpoLUNOIj4KPGhlYWQ+CjxtZXRhIGNoYXJzZXQ9IlVURi04IiAvPgo8bWV0YSBuYW1lPSJ2aWV3cG9ydCIgY29udGVudD0id2lkdGg9ZGV2aWNlLXdpZHRoLCBpbml0aWFsLXNjYWxlPTEuMCwgbWF4aW11bS1zY2FsZT0xLjAsIHVzZXItc2NhbGFibGU9bm8iIC8+Cjx0aXRsZT5EaWN0YXRpb24gQ2xvdWQ8L3RpdGxlPgo8c3R5bGU+CiAgKiB7IGJveC1zaXppbmc6IGJvcmRlci1ib3g7IC13ZWJraXQtdGFwLWhpZ2hsaWdodC1jb2xvcjogdHJhbnNwYXJlbnQ7IH0KICBib2R5IHsKICAgIG1hcmdpbjogMDsKICAgIGZvbnQtZmFtaWx5OiAtYXBwbGUtc3lzdGVtLCBCbGlua01hY1N5c3RlbUZvbnQsICJTZWdvZSBVSSIsIFJvYm90bywgIlBpbmdGYW5nIFNDIiwgIk1pY3Jvc29mdCBZYUhlaSIsIHNhbnMtc2VyaWY7CiAgICBiYWNrZ3JvdW5kOiAjMTIxODIwOwogICAgY29sb3I6ICNmM2Y2ZmE7CiAgICBtaW4taGVpZ2h0OiAxMDB2aDsKICAgIGRpc3BsYXk6IGZsZXg7CiAgICBqdXN0aWZ5LWNvbnRlbnQ6IGNlbnRlcjsKICAgIHBhZGRpbmc6IDE0cHg7CiAgfQogIC5jYXJkIHsKICAgIHdpZHRoOiAxMDAlOwogICAgbWF4LXdpZHRoOiA0NDBweDsKICAgIGJhY2tncm91bmQ6ICMxYzI1MzE7CiAgICBib3JkZXItcmFkaXVzOiAxOHB4OwogICAgcGFkZGluZzogMThweDsKICAgIGJveC1zaGFkb3c6IDAgMTJweCAzMHB4IHJnYmEoMCwwLDAsMC4zNSk7CiAgICBkaXNwbGF5OiBmbGV4OwogICAgZmxleC1kaXJlY3Rpb246IGNvbHVtbjsKICAgIGdhcDogMTJweDsKICB9CiAgLnRvcGJhciB7CiAgICBkaXNwbGF5OiBmbGV4OwogICAganVzdGlmeS1jb250ZW50OiBzcGFjZS1iZXR3ZWVuOwogICAgYWxpZ24taXRlbXM6IGNlbnRlcjsKICAgIGJhY2tncm91bmQ6ICMyNTMxNDA7CiAgICBwYWRkaW5nOiAxMHB4IDE0cHg7CiAgICBib3JkZXItcmFkaXVzOiAxMnB4OwogICAgZm9udC13ZWlnaHQ6IDcwMDsKICAgIGZvbnQtc2l6ZTogMTVweDsKICB9CiAgLmhlYXJ0cyB7IGZvbnQtc2l6ZTogMThweDsgbGV0dGVyLXNwYWNpbmc6IDJweDsgfQogIC5zdWJiYXIgewogICAgZGlzcGxheTogZmxleDsKICAgIGp1c3RpZnktY29udGVudDogc3BhY2UtYmV0d2VlbjsKICAgIGNvbG9yOiAjOWZiMGMzOwogICAgZm9udC1zaXplOiAxMnB4OwogIH0KICAuY29udHJvbHMtcm93IHsKICAgIGRpc3BsYXk6IGZsZXg7CiAgICBnYXA6IDhweDsKICAgIGFsaWduLWl0ZW1zOiBjZW50ZXI7CiAgfQogIHNlbGVjdCB7CiAgICBmbGV4OiAxOwogICAgYmFja2dyb3VuZDogIzEyMTgyMDsKICAgIGNvbG9yOiAjZTJlY2Y3OwogICAgYm9yZGVyOiAxcHggc29saWQgIzM1NDc1ZTsKICAgIGJvcmRlci1yYWRpdXM6IDEwcHg7CiAgICBwYWRkaW5nOiA4cHggMTBweDsKICAgIGZvbnQtc2l6ZTogMTNweDsKICAgIG91dGxpbmU6IG5vbmU7CiAgfQogIC5idG4tbWluaSB7CiAgICBiYWNrZ3JvdW5kOiAjMjUzMTQwOwogICAgY29sb3I6ICNjZmUwZjU7CiAgICBib3JkZXI6IDFweCBzb2xpZCAjMzg0OTVlOwogICAgYm9yZGVyLXJhZGl1czogMTBweDsKICAgIHBhZGRpbmc6IDhweCAxMXB4OwogICAgZm9udC1zaXplOiAxMnB4OwogICAgZm9udC13ZWlnaHQ6IDcwMDsKICAgIGN1cnNvcjogcG9pbnRlcjsKICAgIHdoaXRlLXNwYWNlOiBub3dyYXA7CiAgfQogIC5tZWFuaW5nLWJveCB7CiAgICBiYWNrZ3JvdW5kOiAjMjMyZjNlOwogICAgYm9yZGVyLXJhZGl1czogMTRweDsKICAgIHBhZGRpbmc6IDIwcHggMTRweDsKICAgIHRleHQtYWxpZ246IGNlbnRlcjsKICB9CiAgLm1lYW5pbmctbGFiZWwgeyBmb250LXNpemU6IDEycHg7IGNvbG9yOiAjOGZhMmI3OyBtYXJnaW4tYm90dG9tOiA2cHg7IH0KICAubWVhbmluZy10ZXh0IHsgZm9udC1zaXplOiAyMnB4OyBmb250LXdlaWdodDogODAwOyBjb2xvcjogI2ZmZmZmZjsgfQogIC5idG4gewogICAgd2lkdGg6IDEwMCU7CiAgICBib3JkZXI6IG5vbmU7CiAgICBib3JkZXItcmFkaXVzOiAxMnB4OwogICAgcGFkZGluZzogMTNweCAxNnB4OwogICAgZm9udC1zaXplOiAxNnB4OwogICAgZm9udC13ZWlnaHQ6IDcwMDsKICAgIGN1cnNvcjogcG9pbnRlcjsKICAgIHRyYW5zaXRpb246IHRyYW5zZm9ybSAwLjA4cyBlYXNlOwogIH0KICAuYnRuOmFjdGl2ZSB7IHRyYW5zZm9ybTogc2NhbGUoMC45OCk7IH0KICAuYnRuLWF1ZGlvIHsgYmFja2dyb3VuZDogIzJkNDM1ZTsgY29sb3I6ICNlOGYxZmI7IH0KICAuYnRuLXN1Ym1pdCB7IGJhY2tncm91bmQ6ICMyMmEwNWI7IGNvbG9yOiAjZmZmZmZmOyBmb250LXNpemU6IDE3cHg7IH0KICAuYnRuLXJlc3RhcnQgeyBiYWNrZ3JvdW5kOiAjM2I4MmY2OyBjb2xvcjogI2ZmZmZmZjsgbWFyZ2luLXRvcDogNHB4OyB9CiAgaW5wdXRbdHlwZT0idGV4dCJdIHsKICAgIHdpZHRoOiAxMDAlOwogICAgcGFkZGluZzogMTRweCAxNHB4OwogICAgZm9udC1zaXplOiAxOXB4OwogICAgdGV4dC1hbGlnbjogY2VudGVyOwogICAgYm9yZGVyLXJhZGl1czogMTJweDsKICAgIGJvcmRlcjogMnB4IHNvbGlkICMzMzQzNTg7CiAgICBiYWNrZ3JvdW5kOiAjMTIxODIwOwogICAgY29sb3I6ICNmZmZmZmY7CiAgICBvdXRsaW5lOiBub25lOwogIH0KICBpbnB1dFt0eXBlPSJ0ZXh0Il06Zm9jdXMgeyBib3JkZXItY29sb3I6ICMzOGJkZjg7IH0KICAuZmVlZGJhY2sgewogICAgbWluLWhlaWdodDogMjRweDsKICAgIHRleHQtYWxpZ246IGNlbnRlcjsKICAgIGZvbnQtc2l6ZTogMTVweDsKICAgIGZvbnQtd2VpZ2h0OiA3MDA7CiAgfQogIC5vayB7IGNvbG9yOiAjMzRkMzk5OyB9CiAgLmVyciB7IGNvbG9yOiAjZjg3MTcxOyB9CiAgLnRpcCB7CiAgICBmb250LXNpemU6IDEycHg7CiAgICBjb2xvcjogIzdkOTBhNjsKICAgIHRleHQtYWxpZ246IGNlbnRlcjsKICAgIGxpbmUtaGVpZ2h0OiAxLjU7CiAgfQo8L3N0eWxlPgo8L2hlYWQ+Cjxib2R5PgogIDxkaXYgY2xhc3M9ImNhcmQiPgogICAgPGRpdiBjbGFzcz0idG9wYmFyIj4KICAgICAgPGRpdiBpZD0iaGVhcnRzIiBjbGFzcz0iaGVhcnRzIj4mIzEwMDg0OyYjNjUwMzk7JiMxMDA4NDsmIzY1MDM5OyYjMTAwODQ7JiM2NTAzOTs8L2Rpdj4KICAgICAgPGRpdiBpZD0ic2NvcmVJbmZvIj7lvpfliIY6IDAgfCDov57lh7s6IDA8L2Rpdj4KICAgIDwvZGl2PgoKICAgIDxkaXYgY2xhc3M9InN1YmJhciI+CiAgICAgIDxzcGFuIGlkPSJiZXN0SW5mbyI+5pyA6auY5YiGOiAwIHwg5pyA6auY6L+e5Ye7OiAwPC9zcGFuPgogICAgICA8c3BhbiBpZD0icmVtYWluSW5mbyI+5Ymp5L2ZOiAwIC8gMDwvc3Bhbj4KICAgIDwvZGl2PgoKICAgIDxkaXYgY2xhc3M9ImNvbnRyb2xzLXJvdyI+CiAgICAgIDxzZWxlY3QgaWQ9Imxlc3NvblNlbGVjdCIgb25jaGFuZ2U9Im9uTGVzc29uQ2hhbmdlKCkiPjwvc2VsZWN0PgogICAgICA8YnV0dG9uIGNsYXNzPSJidG4tbWluaSIgb25jbGljaz0icmVsb2FkQmFuaygpIj7ph43ovb3or43lupM8L2J1dHRvbj4KICAgIDwvZGl2PgoKICAgIDxkaXYgY2xhc3M9Im1lYW5pbmctYm94Ij4KICAgICAgPGRpdiBjbGFzcz0ibWVhbmluZy1sYWJlbCI+5o+Q56S65L+h5oGvPC9kaXY+CiAgICAgIDxkaXYgaWQ9Im1lYW5pbmdUZXh0IiBjbGFzcz0ibWVhbmluZy10ZXh0Ij7liqDovb3kuK0uLi48L2Rpdj4KICAgIDwvZGl2PgoKICAgIDxidXR0b24gaWQ9InBsYXlCdG4iIGNsYXNzPSJidG4gYnRuLWF1ZGlvIiBvbmNsaWNrPSJwbGF5QXVkaW8oKSI+5pKt5pS+IC8g6YeN5ZCs55yf5Lq65Y+R6Z+zPC9idXR0b24+CgogICAgPGlucHV0IGlkPSJhbnN3ZXJJbnB1dCIgdHlwZT0idGV4dCIgYXV0b2NvbXBsZXRlPSJvZmYiIGF1dG9jYXBpdGFsaXplPSJvZmYiIHNwZWxsY2hlY2s9ImZhbHNlIiBwbGFjZWhvbGRlcj0i6L6T5YWl6Iux5paH5ou85YaZ5ZCO5oyJ5Zue6L2m5oiW5o+Q5LqkIiAvPgoKICAgIDxidXR0b24gaWQ9InN1Ym1pdEJ0biIgY2xhc3M9ImJ0biBidG4tc3VibWl0IiBvbmNsaWNrPSJzdWJtaXRBbnN3ZXIoKSI+56Gu6K6k5pS75Ye7PC9idXR0b24+CgogICAgPGRpdiBpZD0iZmVlZGJhY2siIGNsYXNzPSJmZWVkYmFjayI+PC9kaXY+CgogICAgPGJ1dHRvbiBpZD0icmVzdGFydEJ0biIgY2xhc3M9ImJ0biBidG4tcmVzdGFydCIgc3R5bGU9ImRpc3BsYXk6bm9uZTsiIG9uY2xpY2s9InJlc3RhcnRHYW1lKCkiPuWGjeadpeS4gOWxgDwvYnV0dG9uPgoKICAgIDxkaXYgaWQ9InNvdXJjZVRpcCIgY2xhc3M9InRpcCI+6K+N5bqT5Yqg6L295LitLi4uPC9kaXY+CiAgPC9kaXY+Cgo8c2NyaXB0PgogIGxldCBhdWRpb1BsYXllciA9IG5ldyBBdWRpbygpOwogIGxldCBsYXN0Tm9uY2UgPSAtMTsKCiAgZnVuY3Rpb24gZ2V0TG9jYWxCZXN0KCkgewogICAgcmV0dXJuIHsKICAgICAgYmVzdFNjb3JlOiBwYXJzZUludChsb2NhbFN0b3JhZ2UuZ2V0SXRlbSgiZGljdGF0aW9uX2Jlc3Rfc2NvcmUiKSB8fCAiMCIsIDEwKSB8fCAwLAogICAgICBiZXN0Q29tYm86IHBhcnNlSW50KGxvY2FsU3RvcmFnZS5nZXRJdGVtKCJkaWN0YXRpb25fYmVzdF9jb21ibyIpIHx8ICIwIiwgMTApIHx8IDAKICAgIH07CiAgfQoKICBmdW5jdGlvbiB1cGRhdGVMb2NhbEJlc3Qoc2NvcmUsIGNvbWJvKSB7CiAgICBjb25zdCBjdXIgPSBnZXRMb2NhbEJlc3QoKTsKICAgIGNvbnN0IG5leHRTY29yZSA9IE1hdGgubWF4KGN1ci5iZXN0U2NvcmUsIHNjb3JlIHx8IDApOwogICAgY29uc3QgbmV4dENvbWJvID0gTWF0aC5tYXgoY3VyLmJlc3RDb21ibywgY29tYm8gfHwgMCk7CiAgICBsb2NhbFN0b3JhZ2Uuc2V0SXRlbSgiZGljdGF0aW9uX2Jlc3Rfc2NvcmUiLCBTdHJpbmcobmV4dFNjb3JlKSk7CiAgICBsb2NhbFN0b3JhZ2Uuc2V0SXRlbSgiZGljdGF0aW9uX2Jlc3RfY29tYm8iLCBTdHJpbmcobmV4dENvbWJvKSk7CiAgICByZXR1cm4geyBiZXN0U2NvcmU6IG5leHRTY29yZSwgYmVzdENvbWJvOiBuZXh0Q29tYm8gfTsKICB9CgogIGZ1bmN0aW9uIHJlbmRlckxlc3NvbnMobGVzc29ucywgc2VsZWN0ZWQpIHsKICAgIGNvbnN0IHNlbCA9IGRvY3VtZW50LmdldEVsZW1lbnRCeUlkKCJsZXNzb25TZWxlY3QiKTsKICAgIGNvbnN0IHByZXZWYWx1ZSA9IHNlbC52YWx1ZTsKICAgIHNlbC5pbm5lckhUTUwgPSAiIjsKCiAgICBjb25zdCBhbGxPcHQgPSBkb2N1bWVudC5jcmVhdGVFbGVtZW50KCJvcHRpb24iKTsKICAgIGFsbE9wdC52YWx1ZSA9ICJBTEwiOwogICAgYWxsT3B0LnRleHRDb250ZW50ID0gIuWFqOmDqOivvuasoe+8iOS5seW6j+mXr+WFs++8iSI7CiAgICBzZWwuYXBwZW5kQ2hpbGQoYWxsT3B0KTsKCiAgICAobGVzc29ucyB8fCBbXSkuZm9yRWFjaChsZXMgPT4gewogICAgICBjb25zdCBvcHQgPSBkb2N1bWVudC5jcmVhdGVFbGVtZW50KCJvcHRpb24iKTsKICAgICAgb3B0LnZhbHVlID0gbGVzOwogICAgICBvcHQudGV4dENvbnRlbnQgPSBsZXM7CiAgICAgIHNlbC5hcHBlbmRDaGlsZChvcHQpOwogICAgfSk7CgogICAgc2VsLnZhbHVlID0gc2VsZWN0ZWQgfHwgcHJldlZhbHVlIHx8ICJBTEwiOwogIH0KCiAgZnVuY3Rpb24gcmVuZGVyU3RhdGUoZGF0YSwgYXV0b1BsYXlJZk5ldyA9IGZhbHNlKSB7CiAgICBjb25zdCBiZXN0ID0gdXBkYXRlTG9jYWxCZXN0KGRhdGEuc2NvcmUsIGRhdGEuY29tYm8pOwoKICAgIGRvY3VtZW50LmdldEVsZW1lbnRCeUlkKCJoZWFydHMiKS50ZXh0Q29udGVudCA9ICLinaTvuI8iLnJlcGVhdChkYXRhLmhlYXJ0cykgKyAi8J+WpCIucmVwZWF0KE1hdGgubWF4KDAsIDMgLSBkYXRhLmhlYXJ0cykpOwogICAgZG9jdW1lbnQuZ2V0RWxlbWVudEJ5SWQoInNjb3JlSW5mbyIpLnRleHRDb250ZW50ID0gYOW+l+WIhjogJHtkYXRhLnNjb3JlfSB8IOi/nuWHuzogJHtkYXRhLmNvbWJvfWA7CiAgICBkb2N1bWVudC5nZXRFbGVtZW50QnlJZCgiYmVzdEluZm8iKS50ZXh0Q29udGVudCA9IGDmnIDpq5jliIY6ICR7YmVzdC5iZXN0U2NvcmV9IHwg5pyA6auY6L+e5Ye7OiAke2Jlc3QuYmVzdENvbWJvfWA7CiAgICBkb2N1bWVudC5nZXRFbGVtZW50QnlJZCgicmVtYWluSW5mbyIpLnRleHRDb250ZW50ID0gYOWJqeS9mTogJHtkYXRhLnJlbWFpbmluZ30gLyAke2RhdGEud29yZF9jb3VudH1gOwogICAgZG9jdW1lbnQuZ2V0RWxlbWVudEJ5SWQoIm1lYW5pbmdUZXh0IikudGV4dENvbnRlbnQgPSBkYXRhLmN1cnJlbnRfbWVhbmluZyB8fCAi5bey5a6M5oiQIjsKICAgIGRvY3VtZW50LmdldEVsZW1lbnRCeUlkKCJzb3VyY2VUaXAiKS50ZXh0Q29udGVudCA9IGDlvZPliY3or43lupPvvJoke2RhdGEuc291cmNlX25hbWV9YDsKCiAgICByZW5kZXJMZXNzb25zKGRhdGEubGVzc29ucywgZGF0YS5zZWxlY3RlZF9sZXNzb24pOwoKICAgIGNvbnN0IGZiID0gZG9jdW1lbnQuZ2V0RWxlbWVudEJ5SWQoImZlZWRiYWNrIik7CiAgICBmYi50ZXh0Q29udGVudCA9IGRhdGEubGFzdF9mZWVkYmFjayB8fCAiIjsKICAgIGZiLmNsYXNzTmFtZSA9ICJmZWVkYmFjayAiICsgKGRhdGEubGFzdF9jb3JyZWN0ID09PSB0cnVlID8gIm9rIiA6IGRhdGEubGFzdF9jb3JyZWN0ID09PSBmYWxzZSA/ICJlcnIiIDogIiIpOwoKICAgIGNvbnN0IGlucHV0ID0gZG9jdW1lbnQuZ2V0RWxlbWVudEJ5SWQoImFuc3dlcklucHV0Iik7CiAgICBjb25zdCBzdWJtaXRCdG4gPSBkb2N1bWVudC5nZXRFbGVtZW50QnlJZCgic3VibWl0QnRuIik7CiAgICBjb25zdCByZXN0YXJ0QnRuID0gZG9jdW1lbnQuZ2V0RWxlbWVudEJ5SWQoInJlc3RhcnRCdG4iKTsKCiAgICBpZiAoZGF0YS5zdGF0dXMgIT09ICJwbGF5aW5nIikgewogICAgICBpbnB1dC5kaXNhYmxlZCA9IHRydWU7CiAgICAgIHN1Ym1pdEJ0bi5kaXNhYmxlZCA9IHRydWU7CiAgICAgIHJlc3RhcnRCdG4uc3R5bGUuZGlzcGxheSA9ICJibG9jayI7CiAgICB9IGVsc2UgewogICAgICBpbnB1dC5kaXNhYmxlZCA9IGZhbHNlOwogICAgICBzdWJtaXRCdG4uZGlzYWJsZWQgPSBmYWxzZTsKICAgICAgcmVzdGFydEJ0bi5zdHlsZS5kaXNwbGF5ID0gIm5vbmUiOwogICAgfQoKICAgIGlmIChhdXRvUGxheUlmTmV3ICYmIGRhdGEuc3RhdHVzID09PSAicGxheWluZyIgJiYgZGF0YS5hdWRpb19ub25jZSAhPT0gbGFzdE5vbmNlKSB7CiAgICAgIGxhc3ROb25jZSA9IGRhdGEuYXVkaW9fbm9uY2U7CiAgICAgIHBsYXlBdWRpbygpOwogICAgfQogIH0KCiAgYXN5bmMgZnVuY3Rpb24gZmV0Y2hTdGF0ZShhdXRvUGxheUlmTmV3ID0gZmFsc2UpIHsKICAgIGNvbnN0IHJlcyA9IGF3YWl0IGZldGNoKCIvYXBpL3N0YXRlIik7CiAgICBjb25zdCBkYXRhID0gYXdhaXQgcmVzLmpzb24oKTsKICAgIHJlbmRlclN0YXRlKGRhdGEsIGF1dG9QbGF5SWZOZXcpOwogIH0KCiAgZnVuY3Rpb24gcGxheUF1ZGlvKCkgewogICAgY29uc3QgdCA9IERhdGUubm93KCk7CiAgICBhdWRpb1BsYXllci5wYXVzZSgpOwogICAgYXVkaW9QbGF5ZXIuc3JjID0gYC9hcGkvYXVkaW8/dD0ke3R9YDsKICAgIGF1ZGlvUGxheWVyLnBsYXkoKS5jYXRjaCgoKSA9PiB7fSk7CiAgfQoKICBhc3luYyBmdW5jdGlvbiBzdWJtaXRBbnN3ZXIoKSB7CiAgICBjb25zdCBpbnB1dCA9IGRvY3VtZW50LmdldEVsZW1lbnRCeUlkKCJhbnN3ZXJJbnB1dCIpOwogICAgY29uc3QgYW5zID0gaW5wdXQudmFsdWUudHJpbSgpOwogICAgaWYgKCFhbnMpIHJldHVybjsKCiAgICBjb25zdCByZXMgPSBhd2FpdCBmZXRjaCgiL2FwaS9hbnN3ZXIiLCB7CiAgICAgIG1ldGhvZDogIlBPU1QiLAogICAgICBoZWFkZXJzOiB7ICJDb250ZW50LVR5cGUiOiAiYXBwbGljYXRpb24vanNvbiIgfSwKICAgICAgYm9keTogSlNPTi5zdHJpbmdpZnkoeyBhbnN3ZXI6IGFucyB9KQogICAgfSk7CiAgICBjb25zdCBkYXRhID0gYXdhaXQgcmVzLmpzb24oKTsKICAgIGlucHV0LnZhbHVlID0gIiI7CiAgICByZW5kZXJTdGF0ZShkYXRhLCBmYWxzZSk7CgogICAgaWYgKGRhdGEuc3RhdHVzID09PSAicGxheWluZyIpIHsKICAgICAgc2V0VGltZW91dCgoKSA9PiB7CiAgICAgICAgZmV0Y2hTdGF0ZSh0cnVlKTsKICAgICAgICBpbnB1dC5mb2N1cygpOwogICAgICB9LCBkYXRhLmxhc3RfY29ycmVjdCA/IDY1MCA6IDE0MDApOwogICAgfQogIH0KCiAgYXN5bmMgZnVuY3Rpb24gcmVzdGFydEdhbWUoKSB7CiAgICBjb25zdCByZXMgPSBhd2FpdCBmZXRjaCgiL2FwaS9yZXN0YXJ0IiwgeyBtZXRob2Q6ICJQT1NUIiB9KTsKICAgIGNvbnN0IGRhdGEgPSBhd2FpdCByZXMuanNvbigpOwogICAgbGFzdE5vbmNlID0gLTE7CiAgICByZW5kZXJTdGF0ZShkYXRhLCB0cnVlKTsKICAgIGRvY3VtZW50LmdldEVsZW1lbnRCeUlkKCJhbnN3ZXJJbnB1dCIpLmZvY3VzKCk7CiAgfQoKICBhc3luYyBmdW5jdGlvbiBvbkxlc3NvbkNoYW5nZSgpIHsKICAgIGNvbnN0IGxlcyA9IGRvY3VtZW50LmdldEVsZW1lbnRCeUlkKCJsZXNzb25TZWxlY3QiKS52YWx1ZTsKICAgIGNvbnN0IHJlcyA9IGF3YWl0IGZldGNoKCIvYXBpL2xlc3NvbiIsIHsKICAgICAgbWV0aG9kOiAiUE9TVCIsCiAgICAgIGhlYWRlcnM6IHsgIkNvbnRlbnQtVHlwZSI6ICJhcHBsaWNhdGlvbi9qc29uIiB9LAogICAgICBib2R5OiBKU09OLnN0cmluZ2lmeSh7IGxlc3NvbjogbGVzIH0pCiAgICB9KTsKICAgIGNvbnN0IGRhdGEgPSBhd2FpdCByZXMuanNvbigpOwogICAgbGFzdE5vbmNlID0gLTE7CiAgICByZW5kZXJTdGF0ZShkYXRhLCB0cnVlKTsKICAgIGRvY3VtZW50LmdldEVsZW1lbnRCeUlkKCJhbnN3ZXJJbnB1dCIpLmZvY3VzKCk7CiAgfQoKICBhc3luYyBmdW5jdGlvbiByZWxvYWRCYW5rKCkgewogICAgY29uc3QgbGVzID0gZG9jdW1lbnQuZ2V0RWxlbWVudEJ5SWQoImxlc3NvblNlbGVjdCIpLnZhbHVlOwogICAgY29uc3QgcmVzID0gYXdhaXQgZmV0Y2goIi9hcGkvcmVsb2FkIiwgewogICAgICBtZXRob2Q6ICJQT1NUIiwKICAgICAgaGVhZGVyczogeyAiQ29udGVudC1UeXBlIjogImFwcGxpY2F0aW9uL2pzb24iIH0sCiAgICAgIGJvZHk6IEpTT04uc3RyaW5naWZ5KHsgbGVzc29uOiBsZXMgfSkKICAgIH0pOwogICAgY29uc3QgZGF0YSA9IGF3YWl0IHJlcy5qc29uKCk7CiAgICBsYXN0Tm9uY2UgPSAtMTsKICAgIHJlbmRlclN0YXRlKGRhdGEsIHRydWUpOwogICAgZG9jdW1lbnQuZ2V0RWxlbWVudEJ5SWQoImZlZWRiYWNrIikudGV4dENvbnRlbnQgPSBg5bey6YeN6L296K+N5bqT77yI5YWxICR7ZGF0YS53b3JkX2NvdW50fSDor43vvIlgOwogICAgZG9jdW1lbnQuZ2V0RWxlbWVudEJ5SWQoImZlZWRiYWNrIikuY2xhc3NOYW1lID0gImZlZWRiYWNrIG9rIjsKICB9CgogIGRvY3VtZW50LmdldEVsZW1lbnRCeUlkKCJhbnN3ZXJJbnB1dCIpLmFkZEV2ZW50TGlzdGVuZXIoImtleWRvd24iLCBmdW5jdGlvbihlKSB7CiAgICBpZiAoZS5rZXkgPT09ICJFbnRlciIpIHsKICAgICAgZS5wcmV2ZW50RGVmYXVsdCgpOwogICAgICBzdWJtaXRBbnN3ZXIoKTsKICAgIH0KICB9KTsKCiAgZmV0Y2hTdGF0ZSh0cnVlKTsKPC9zY3JpcHQ+CjwvYm9keT4KPC9odG1sPgo="
HTML_TEMPLATE = base64.b64decode(_HTML_B64).decode("utf-8")

def serialize_state():
    return {
        "hearts": GAME_STATE["hearts"],
        "score": GAME_STATE["score"],
        "combo": GAME_STATE["combo"],
        "selected_lesson": GAME_STATE["selected_lesson"],
        "lessons": GAME_STATE["lessons"],
        "remaining": len(GAME_STATE["queue"]),
        "word_count": GAME_STATE["word_count"],
        "current_meaning": GAME_STATE["current_meaning"],
        "status": GAME_STATE["status"],
        "last_feedback": GAME_STATE["last_feedback"],
        "last_correct": GAME_STATE["last_correct"],
        "audio_nonce": GAME_STATE["audio_nonce"],
        "source_name": GAME_STATE["source_name"],
    }

@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE)

@app.route("/api/state")
def api_state():
    with _state_lock:
        return jsonify(serialize_state())

@app.route("/api/audio")
def api_audio():
    with _state_lock:
        word = GAME_STATE.get("current_word", "").strip()
    if not word:
        return "No word", 404
    try:
        mp3_path = ensure_audio_sync(word, VOICE)
        return send_file(mp3_path, mimetype="audio/mpeg")
    except Exception as e:
        return f"Audio error: {e}", 500

@app.route("/api/answer", methods=["POST"])
def api_answer():
    with _state_lock:
        if GAME_STATE["status"] != "playing":
            return jsonify(serialize_state())
        payload = request.get_json(silent=True) or {}
        user_input = str(payload.get("answer", "")).strip().lower()
        target = GAME_STATE["current_word"].strip().lower()
        if not user_input:
            return jsonify(serialize_state())
        if user_input == target:
            GAME_STATE["combo"] += 1
            points = 10 + (GAME_STATE["combo"] - 1) * 5
            GAME_STATE["score"] += points
            GAME_STATE["last_correct"] = True
            GAME_STATE["last_feedback"] = f"+{points} pts (Combo {GAME_STATE['combo']})"
            if GAME_STATE["queue"]:
                GAME_STATE["queue"].pop(0)
            if not GAME_STATE["queue"]:
                GAME_STATE["status"] = "won"
                GAME_STATE["current_word"] = ""
                GAME_STATE["current_meaning"] = "Cleared!"
                GAME_STATE["last_feedback"] = f"Final Score: {GAME_STATE['score']}"
            else:
                GAME_STATE["current_word"], GAME_STATE["current_meaning"] = GAME_STATE["queue"][0]
                GAME_STATE["audio_nonce"] += 1
        else:
            GAME_STATE["hearts"] -= 1
            GAME_STATE["combo"] = 0
            GAME_STATE["last_correct"] = False
            GAME_STATE["last_feedback"] = f"Wrong! Answer: {GAME_STATE['current_word']}"
            if GAME_STATE["hearts"] <= 0:
                GAME_STATE["hearts"] = 0
                GAME_STATE["status"] = "lost"
                GAME_STATE["current_meaning"] = "Game Over"
            else:
                if GAME_STATE["queue"]:
                    failed = GAME_STATE["queue"].pop(0)
                    GAME_STATE["queue"].append(failed)
                    GAME_STATE["current_word"], GAME_STATE["current_meaning"] = GAME_STATE["queue"][0]
                    GAME_STATE["audio_nonce"] += 1
        return jsonify(serialize_state())

@app.route("/api/restart", methods=["POST"])
def api_restart():
    with _state_lock:
        start_new_game_state()
        return jsonify(serialize_state())

@app.route("/api/lesson", methods=["POST"])
def api_lesson():
    payload = request.get_json(silent=True) or {}
    les = str(payload.get("lesson", "ALL"))
    with _state_lock:
        start_new_game_state(les)
        return jsonify(serialize_state())

@app.route("/api/reload", methods=["POST"])
def api_reload():
    payload = request.get_json(silent=True) or {}
    les = payload.get("lesson")
    with _state_lock:
        start_new_game_state(str(les) if les else None)
        return jsonify(serialize_state())

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
