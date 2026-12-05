# THUMBNAIL STUDIO AI

Upload an Excel workbook and a design reference; get a 2000×1500 Etsy thumbnail (PNG) and a
1920×1080 instructional video (MP4, 10–60 s), then edit either by text, voice or image.

## Files
| File | Role |
|---|---|
| `app.py` | Streamlit interface, session state, version history |
| `engine.py` | Workbook analysis, colour extraction, image checks, text fitting |
| `ai_service.py` | Gemini calls, grounding checks, test-mode editor, local speech-to-text |
| `thumbnail_generator.py` | Pillow thumbnail rendering and edits |
| `video_generator.py` | Scenes, animation, narration, music, MP4 encoding |
| `packages.txt` | System packages for Streamlit Cloud (speech engine, fonts) |

## 1. Install Python
Install Python 3.12 from https://www.python.org/downloads/ (on Windows tick "Add Python to PATH").

## 2. Install dependencies
```bash
cd thumbnail-studio-ai
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```
Voiceover uses a free local engine: built in on Windows and macOS; on Linux
`sudo apt install espeak-ng`.

## 3. Gemini API key and secrets
Create a key at https://aistudio.google.com/apikey, then copy
`.streamlit/secrets.toml.example` to `.streamlit/secrets.toml`:
```toml
GEMINI_API_KEY = "your-key"
```
The default model is set in `ai_service.py` and can be overridden with `GEMINI_MODEL`.

## 4. Run
```bash
streamlit run app.py
```
Without a key the app starts in **Local test mode**: rule-based content, a keyword-only editor,
and watermarked outputs. It is not AI.

## 5. Upload to GitHub
Create an empty repository on github.com, then:
```bash
git init
git add .
git status          # confirm .streamlit/secrets.toml is NOT listed
git commit -m "Thumbnail Studio AI"
git branch -M main
git remote add origin https://github.com/YOUR_NAME/thumbnail-studio-ai.git
git push -u origin main
```

## 6. Deploy on Streamlit Community Cloud
1. Go to https://share.streamlit.io and sign in with GitHub.
2. Create an app: pick the repository, branch `main`, file `app.py`.
3. In **Advanced settings** choose Python 3.12 and paste your secrets (`GEMINI_API_KEY = "..."`).
4. Deploy. `requirements.txt` and `packages.txt` are installed automatically.

Anyone who can open a public app uses your Gemini quota; restrict viewers if that matters.

## Using the editor
- *Change the background to light gray.* / *Replace green with navy blue.*
- *Make the title larger.* / *Add a professional laptop mockup.* / *Make it more minimalist.*
- *Add an explanation of the Budget Tracker sheet.* / *Increase the video caption size.*

Each edit builds on the current version. Restore older versions on the **Export** tab.

## Privacy
The workbook is read in memory and never modified. Gemini receives sheet names, headers, data
*types*, formula patterns (text literals removed), dropdown options, KPI labels and your reference
images. It does not receive the file or cell values. Headers, sheet names and dropdown options may
themselves be sensitive, so check them. The **thumbnail and video show real preview cells** from your
workbook (emails, long numbers and name-like columns are masked, but this is pattern matching):
upload a copy with sample data and review outputs before publishing.

## Limitations
- Worksheets are drawn as illustrations, not screenshots. Excel charts are detected but not redrawn.
- Formula results appear only if Excel saved them in the file; otherwise cells read "ƒx auto".
- Edits are limited to the design controls (text, colours, sizes, layout, mockup, scenes, audio).
  New photos or artwork need an image-generation model, which is not integrated; such requests are
  listed as unsupported.
- The check against invented features is keyword-based. Proofread AI-written text.
- Version history lasts for the browser session only.
- The video script and captions are in English.

## Troubleshooting
| Problem | Fix |
|---|---|
| Model unavailable | Set `GEMINI_MODEL` in secrets to a current Flash model |
| Rate limit | Wait and retry; analysis and the design plan are cached |
| No voiceover | Install `espeak-ng` (Linux); the video still renders with captions |
| Transcription fails or app runs out of memory | Set `WHISPER_MODEL = "tiny"`, or type the instruction |
| Microphone blocked | Allow it in the browser, or upload an audio file |
| Slow video | Choose a shorter duration; 1080p rendering is CPU-bound |
| Dependency install fails | Use Python 3.12 |# Excel-Thumbnail-And-Video
