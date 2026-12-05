"""THUMBNAIL STUDIO AI - Streamlit interface and workflow."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path

import streamlit as st

import ai_service
import thumbnail_generator as thumbs
import video_generator as videos
from engine import StudioError, analyze_workbook, file_hash, load_image, png_bytes, reference_analysis

st.set_page_config(page_title="THUMBNAIL STUDIO AI", page_icon="🎬", layout="wide")
st.markdown("""<style>
.block-container{max-width:1250px;padding-top:2rem}
.hero{background:linear-gradient(120deg,#14213d,#3a2f7d 60%,#0f766e);color:#fff;border-radius:18px;
padding:26px 32px;margin-bottom:14px}.hero h1{color:#fff;margin:0;font-size:2rem;letter-spacing:.04em}
.hero p{margin:6px 0 0;opacity:.85}
.stButton button,.stDownloadButton button{border-radius:10px;font-weight:600}
.chip{display:inline-block;width:92px;border-radius:10px;padding:18px 4px 6px;margin:0 8px 8px 0;
text-align:center;font:600 12px monospace;border:1px solid #0002}
</style><div class="hero"><h1>THUMBNAIL STUDIO AI</h1>
<p>Turn an Excel workbook into an Etsy thumbnail and an instructional video, then refine both.</p></div>""",
            unsafe_allow_html=True)

DEFAULTS = {"analysis": None, "source_key": None, "reference": None, "plan": None, "plan_key": None,
            "thumb": None, "video": None, "history": [], "gemini": None, "gemini_key": None,
            "transcript": "", "last_edit": None, "notices": []}
for key, value in DEFAULTS.items():
    st.session_state.setdefault(key, value.copy() if isinstance(value, list) else value)
S = st.session_state


def secret(name: str, default: str = "") -> str:
    try:
        return str(st.secrets.get(name, "") or os.environ.get(name, default))
    except Exception:  # no secrets file at all
        return os.environ.get(name, default)


@st.cache_resource
def workspace_root() -> Path:
    root = Path(tempfile.gettempdir()) / "thumbnail_studio"
    root.mkdir(exist_ok=True)
    for old in root.iterdir():  # clean up abandoned sessions
        if time.time() - old.stat().st_mtime > 12 * 3600:
            shutil.rmtree(old, ignore_errors=True)
    return root


def session_dir() -> Path:
    if "dir" not in S or not Path(S.dir).is_dir():
        S.dir = tempfile.mkdtemp(dir=workspace_root())
    return Path(S.dir)


@st.cache_data(show_spinner=False, max_entries=5, ttl=3600)
def cached_analysis(data: bytes, name: str) -> dict:
    return analyze_workbook(data, name)


@st.cache_resource(show_spinner=False)
def speech_model(size: str):
    return ai_service.load_speech_model(size)


def gemini() -> ai_service.GeminiService:
    key = secret("GEMINI_API_KEY")
    model = secret("GEMINI_MODEL", ai_service.DEFAULT_MODEL)
    ident = file_hash(key, model)
    if S.gemini is None or S.gemini_key != ident:
        S.gemini = ai_service.GeminiService(key, model, secret("GEMINI_FALLBACK_MODEL", ai_service.FALLBACK_MODEL))
        S.gemini_key = ident
    return S.gemini


def add_version(kind: str, item: dict, note: str) -> None:
    number = sum(v["kind"] == kind for v in S.history)
    S.history.append({"kind": kind, "n": number, "note": note, "time": datetime.now().strftime("%H:%M:%S"),
                      **item})


def make_thumbnail(spec: dict, test: bool) -> dict:
    data = png_bytes(thumbs.render(spec, S.analysis, test))
    return {"spec": spec, "png": data, "test": test}


def make_video(spec: dict, test: bool, label: str) -> dict:
    bar = st.progress(0.0, text=label)
    path = session_dir() / f"video_{time.time_ns()}.mp4"
    try:
        result = videos.render_video(spec, S.analysis, str(path), test, lambda p: bar.progress(p, text=label))
    finally:
        bar.empty()
    S.notices += result["warnings"]
    return {"spec": spec, "path": result["path"], "test": test}


def originals(kind: str):
    return next((v for v in S.history if v["kind"] == kind and v["n"] == 0), None)


def show_video(item: dict | None, empty: str) -> None:
    if item and Path(item["path"]).exists():
        st.video(item["path"])
    else:
        st.info(empty)


def show_image(item: dict | None, empty: str) -> None:
    if item:
        st.image(item["png"], width="stretch")
    else:
        st.info(empty)


def downloads(prefix: str) -> None:
    left, right = st.columns(2)
    if S.thumb:
        left.download_button("⬇️ Download PNG", S.thumb["png"], "etsy_thumbnail.png", "image/png",
                             key=f"{prefix}_png", width="stretch")
    if S.video and Path(S.video["path"]).exists():
        right.download_button("⬇️ Download MP4", Path(S.video["path"]).read_bytes(), "instructions.mp4",
                              "video/mp4", key=f"{prefix}_mp4", width="stretch")


with st.sidebar:
    st.header("Mode")
    has_key = bool(secret("GEMINI_API_KEY"))
    test_mode = st.toggle("Local test mode (no Gemini)", value=not has_key)
    if test_mode:
        st.warning("TEST MODE: rule-based text and design. Outputs are watermarked and are not AI-generated.")
    elif has_key:
        st.success("Gemini enabled")
    else:
        st.error("GEMINI_API_KEY is missing. Add it to Streamlit secrets or enable test mode.")
    st.caption("Only workbook structure, headers, formula patterns, dropdown options and your images are "
               "sent to Gemini. The workbook file and its cell data are not.")

tab_gen, tab_edit, tab_export = st.tabs(["✨ Generate", "🪄 AI Edit Studio", "📦 Export"])

# ------------------------------------------------------------ GENERATE
with tab_gen:
    c1, c2 = st.columns(2)
    book = c1.file_uploader("Excel workbook (.xlsx) *", type=["xlsx"])
    sample = c2.file_uploader("Sample thumbnail / design reference *", type=["png", "jpg", "jpeg", "webp"])
    c1, c2 = st.columns(2)
    brand = c1.text_input("Brand name", max_chars=40)
    title = c2.text_input("Custom thumbnail title (optional)", max_chars=60)
    c1, c2, c3 = st.columns([2, 1, 1])
    duration = c1.slider("Video duration (seconds)", 10, 60, 45)
    voiceover = c2.toggle("Voiceover", value=True)
    music = c3.toggle("Background music", value=False)

    key = file_hash(book.getvalue(), sample.getvalue()) if book and sample else None
    if S.source_key and key and key != S.source_key:
        st.info("The uploads changed. Click **Analyze Workbook** to start a new project "
                "(current results will be replaced).")
    if st.button("🔍 Analyze Workbook", type="primary", disabled=not key):
        try:
            with st.spinner("Analyzing workbook and reference…"):
                image = load_image(sample.getvalue())
                analysis = cached_analysis(book.getvalue(), book.name)
            if key != S.source_key:
                S.update(plan=None, plan_key=None, thumb=None, video=None, history=[], last_edit=None)
            S.analysis, S.reference, S.source_key = analysis, image, key
        except StudioError as exc:
            st.error(str(exc))
    if not key:
        st.caption("Upload both files to continue.")

    A = S.analysis
    if A:
        for note in A["notes"]:
            st.warning(note)
        st.subheader("Detected colours")
        ref = reference_analysis(S.reference)
        for heading, palette in (("Workbook palette", list(A["palette"].items())),
                                 ("Reference image", [(f"#{i + 1}", c) for i, c in enumerate(ref["colors"][:5])])):
            chips = "".join(f'<span class="chip" style="background:{c};color:'
                            f'{thumbs.readable("#FFFFFF", c)}">{n}<br>{c}</span>' for n, c in palette)
            st.markdown(f"**{heading}**<br>{chips}", unsafe_allow_html=True)
        st.subheader(f"Worksheets ({len(A['sheets'])})")
        for sheet in A["sheets"]:
            with st.expander(f"{sheet['name']} · {sheet['role']}"):
                st.write(sheet["purpose"])
                st.write(f"**Edit:** {', '.join(sheet['input_columns']) or ', '.join(sheet['input_examples']) or 'no input cells detected'}")
                st.write(f"**Formulas:** {sheet['formula_count']} · **Dropdown/validation rules:** "
                         f"{len(sheet['validations'])} · **Conditional formats:** "
                         f"{len(sheet['conditional_formats'])} · **Charts:** {len(sheet['charts'])} · "
                         f"**Merged ranges:** {sheet['merged_count']}")
                if sheet["formulas"]:
                    st.dataframe(sheet["formulas"], width="stretch")
                if sheet["kpis"]:
                    st.dataframe(sheet["kpis"], width="stretch")

        def get_plan():
            """One Gemini call per (workbook, reference, title, brand); reused for both outputs."""
            if test_mode:
                return None
            ident = file_hash(S.source_key, title, brand)
            if S.plan_key != ident:
                with st.spinner("Planning the design with Gemini…"):
                    S.plan = gemini().plan(A, S.reference, title, brand, videos.candidate_scenes(A))
                    S.plan_key = ident
            return S.plan

        stale = key != S.source_key
        c1, c2 = st.columns(2)
        if c1.button("🖼️ Generate Thumbnail", disabled=stale, width="stretch"):
            try:
                plan = get_plan()
                with st.spinner("Rendering thumbnail…"):
                    spec = thumbs.default_spec(A, reference_analysis(S.reference), title, brand, plan)
                    S.thumb = make_thumbnail(spec, test_mode)
                S.history = [v for v in S.history if v["kind"] != "thumbnail"]
                add_version("thumbnail", S.thumb, "Original")
            except StudioError as exc:
                st.error(str(exc))
        if c2.button("🎞️ Generate Instruction Video", disabled=stale, width="stretch"):
            try:
                plan = get_plan()
                colors = S.thumb["spec"]["colors"] if S.thumb else \
                    thumbs.default_spec(A, reference_analysis(S.reference), title, brand, plan)["colors"]
                spec = videos.default_spec(A, duration, brand, voiceover, music, plan, colors)
                item = make_video(spec, test_mode, "Rendering video (this can take a few minutes)…")
                S.video = item
                for v in [v for v in S.history if v["kind"] == "video"]:
                    Path(v["path"]).unlink(missing_ok=True)
                S.history = [v for v in S.history if v["kind"] != "video"]
                add_version("video", item, "Original")
            except StudioError as exc:
                st.error(str(exc))
        while S.notices:
            st.warning(S.notices.pop(0))
        c1, c2 = st.columns(2)
        with c1:
            show_image(S.thumb, "No thumbnail yet.")
        with c2:
            show_video(S.video, "No video yet.")
        downloads("gen")

# ------------------------------------------------------------ EDIT STUDIO
with tab_edit:
    if not (S.thumb or S.video):
        st.info("Generate a thumbnail or video first.")
    else:
        target_label = st.radio("Editing target", ["Edit Thumbnail Only", "Edit Video Only", "Edit Both"],
                                horizontal=True)
        target = {"Edit Thumbnail Only": "thumbnail", "Edit Video Only": "video", "Edit Both": "both"}[target_label]
        method = st.radio("Instruction method", ["Text", "Voice", "Image reference"], horizontal=True)
        instruction, edit_image_file = "", None
        if method == "Text":
            instruction = st.text_area("Editing instruction", key="text_instruction",
                                       placeholder="e.g. Change the background to light gray.")
        elif method == "Voice":
            st.caption("Allow microphone access in your browser, or upload an audio file instead.")
            recorded = st.audio_input("Record a command") if hasattr(st, "audio_input") else None
            uploaded = st.file_uploader("…or upload audio", type=["wav", "mp3", "m4a", "ogg", "webm", "flac"])
            audio = recorded or uploaded
            if st.button("📝 Transcribe", disabled=audio is None):
                try:
                    data = audio.getvalue()
                    if len(data) > 15 * 1024 * 1024:
                        raise StudioError("Audio files must be under 15 MB.")
                    path = session_dir() / ("command" + (Path(audio.name or "x.wav").suffix or ".wav"))
                    path.write_bytes(data)
                    try:
                        with st.spinner("Transcribing locally (first run downloads the model)…"):
                            S.transcript = ai_service.transcribe(str(path), speech_model(secret("WHISPER_MODEL", "base")))
                    finally:
                        path.unlink(missing_ok=True)
                except StudioError as exc:
                    st.error(str(exc))
            instruction = st.text_area("Recognized text (correct it before applying)", key="transcript")
        else:
            edit_image_file = st.file_uploader("Reference image", type=["png", "jpg", "jpeg", "webp"], key="edit_image")
            instruction = st.text_area("What should be taken from this image? (optional)", key="image_instruction")
            if edit_image_file:
                st.image(edit_image_file, width=320)

        ready = bool(edit_image_file) if method == "Image reference" else bool(instruction.strip())
        if st.button("✅ Apply Changes", type="primary", disabled=not ready):
            S.last_edit = None
            wanted = ["thumbnail", "video"] if target == "both" else [target]
            available = [k for k in wanted if (S.thumb if k == "thumbnail" else S.video)]
            for k in set(wanted) - set(available):
                st.warning(f"There is no {k} yet; generate it first.")
            if available:
                scope = "both" if len(available) == 2 else available[0]
                try:
                    image = load_image(edit_image_file.getvalue()) if edit_image_file else None
                    current_test = test_mode
                    with st.spinner("Interpreting your instruction…"):
                        thumb_spec = S.thumb["spec"] if S.thumb else None
                        video_spec = S.video["spec"] if S.video else None
                        if current_test:
                            plan = ai_service.local_edit(instruction, scope, S.analysis, video_spec, image)
                        else:
                            plan = gemini().interpret_edit(instruction, scope, S.analysis, thumb_spec,
                                                           video_spec, image)
                    note = instruction.strip() or "Image reference applied"
                    changed = []
                    for kind in available:
                        changes = getattr(plan, kind)
                        if changes is None:
                            continue
                        old = S.thumb if kind == "thumbnail" else S.video
                        module = thumbs if kind == "thumbnail" else videos
                        spec = module.apply_changes(old["spec"], changes, S.analysis)
                        if spec == old["spec"]:
                            continue
                        try:
                            test = old["test"] or current_test
                            if kind == "thumbnail":
                                with st.spinner("Updating thumbnail…"):
                                    S.thumb = make_thumbnail(spec, test)
                                add_version(kind, S.thumb, note)
                            else:
                                S.video = make_video(spec, test, "Re-rendering video…")
                                add_version(kind, S.video, note)
                            changed.append(kind)
                        except StudioError as exc:
                            st.error(f"{kind.title()} was left unchanged. {exc}")
                    S.last_edit = {"summary": plan.summary, "changed": changed, "unsupported": plan.unsupported}
                except StudioError as exc:
                    st.error(str(exc))
        while S.notices:
            st.warning(S.notices.pop(0))
        if S.last_edit:
            if S.last_edit["changed"]:
                st.success(f"Updated {' and '.join(S.last_edit['changed'])}: {S.last_edit['summary']}")
            else:
                st.warning("Nothing changed. Try a more specific instruction.")
            if S.last_edit["unsupported"]:
                st.warning("Not applied (unsupported): " + "; ".join(S.last_edit["unsupported"]))

        for kind, current, show in (("thumbnail", S.thumb, show_image), ("video", S.video, show_video)):
            if current:
                st.subheader(f"{kind.title()}: before / after latest edit")
                versions = [v for v in S.history if v["kind"] == kind]
                index = next((i for i, v in enumerate(versions) if v["spec"] is current["spec"]), len(versions) - 1)
                left, right = st.columns(2)
                with left:
                    show(versions[index - 1] if index > 0 else None, "No earlier version yet.")
                with right:
                    show(current, "")

# ------------------------------------------------------------ EXPORT
with tab_export:
    for kind, current, show in (("thumbnail", S.thumb, show_image), ("video", S.video, show_video)):
        st.subheader(f"{kind.title()}: original vs revised")
        first = originals(kind)
        left, right = st.columns(2)
        with left:
            st.caption("Original")
            show(first, f"No {kind} yet.")
        with right:
            st.caption("Latest revision")
            show(current if first and current and current["spec"] is not first["spec"] else None, "No revisions yet.")
    st.subheader("Download current files")
    downloads("export")
    if S.history:
        st.subheader("Version history")
        for i, v in enumerate(S.history):
            cols = st.columns([5, 2, 2])
            mode = " · test mode" if v["test"] else ""
            cols[0].write(f"**{v['kind'].title()} v{v['n']}** · {v['time']}{mode} — {v['note'][:120]}")
            if v["kind"] == "thumbnail":
                cols[1].download_button("Download", v["png"], f"thumbnail_v{v['n']}.png", "image/png", key=f"h{i}")
            elif Path(v["path"]).exists():
                cols[1].download_button("Download", Path(v["path"]).read_bytes(), f"video_v{v['n']}.mp4",
                                        "video/mp4", key=f"h{i}")
            if cols[2].button("Restore", key=f"r{i}"):
                item = {k: v[k] for k in ("spec", "test", "png" if v["kind"] == "thumbnail" else "path")}
                S["thumb" if v["kind"] == "thumbnail" else "video"] = item
                S.last_edit = None
                st.rerun()
