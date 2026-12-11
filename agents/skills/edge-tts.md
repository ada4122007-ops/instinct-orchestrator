# edge-tts (Microsoft voices)

**When:** the room must speak Arabic (or any language) out loud - a voice note, a
read-back, a spoken summary.

**State:** ready. No key, no account, no quota. Tested 2026-12-11: `edge-tts` pip
package, voice `ar-EG-ShakirNeural`, a real Arabic sentence produced a 33,552-byte
MP3, 5.59 s long. No 200-character limit like the browser demos.

**How:**
```bash
pip install edge-tts
python -m edge_tts --voice ar-EG-ShakirNeural --file in.txt --write-media out.mp3
```
Voices worth knowing: `ar-EG-ShakirNeural`, `ar-EG-SalmaNeural`, `ar-SA-HamedNeural`,
`ar-SA-ZariyahNeural`, plus `en-US-*` for English.

**Limits:** needs network to Microsoft's speech endpoint at run time; it is an
unofficial client of the Edge read-aloud service, so it can break without notice.
Fallback: Groq TTS once its terms gate clears.
