# Quran Clips

Separate UI from Clip Factory. Cut Surah clips from a prayer video using a **pasted summary**.

## Workflow

1. Double-click **`start.bat`** in the repo root (starts all three tools and opens this page), or run `tools/quran_clips/server.py` and open **http://localhost:8767**
2. Choose the prayer video: **drop or select** a file, **pick from a folder** (read in place — no upload, best for large files; starts in your `Videos` folder and remembers the last one), or paste a **YouTube link** (fills in the title, and the summary when the description or chapters have times; downloads are kept in `work/clip-jobs/_youtube_cache/` for re-use)
3. **Paste the video title** (or keep the file name) — date, prayer, and place come from this, not from a leftover example date
4. **Paste** the segment summary (Adhan / First Rak'ah / Second Rak'ah / …)
5. Optional: **Parse & review** — play the video next to the detected clips, then edit labels, times (type, nudge, or take the player’s position), reciter / prayer / place / date, and add, remove, merge or split parts. What you see is what gets cut
6. **Parse & cut** → titles + descriptions on tab 2 for YouTube Studio. Re-cutting the same title keeps the old folder and writes `…_2`, `…_3`, …

The form clears as soon as a video is queued, so you can add the next one straight away. **Jobs** lists waiting, running and all saved jobs in `work/clip-jobs/` (kept across restarts), with live progress, logs, **View clips** and **Re-cut**. A finished job shows a notification and never switches tabs. Tab 2 plays each clip and has an **Uploaded to YouTube** tick box. 

**Re-cut** loads a job’s saved video and times back into the editor — no upload. The result is a new `…_N` folder; the source is hardlinked, so it takes no extra space. Jobs made before `request.json` existed only have their final times, which already include the next sound, so **Until next sound** is switched off for those.

The temporary upload copy is deleted after each job (the source stays in the job's `input/`).

## Parsing (DeepSeek preferred)

Set `DEEPSEEK_API_KEY` in the repo-root `.env` (see `.env.example`). When present, summaries are structured via DeepSeek (`deepseek-chat`) into First/Second Rak’ah Fatiha+Surah ranges — more reliable than regex on inconsistent wording.

If the key is **unset**, a local heuristic parser is used. If DeepSeek is set but the call fails, the UI shows the error (no silent fallback).

Each video is parsed as **every recited rak’ah** (2, 3 for Maghrib including a Fatiha-only 3rd, or 4). Date / prayer / place come from the **video title** (file name or the title field), not from a prompt example.

- **Same Surah** (or “further verses” / continued) → **one stitched clip** by default (all rak’ahs)
- **Different Surahs** → **one file per rak’ah** by default
- Override anytime with the **Auto** / **One clip** / **Separate by Surah** control. After a preview, a pill shows what Auto resolved to
- **Until next sound** (checkbox, on by default): after **every** Surah cut, keep going until the next short sound (usually the takbir) finishes, then stop — not a fixed 8 seconds. Combined clips do this after each rak’ah. Uncheck to cut at the listed time. The number is the max seconds to wait for that sound (default 8).

The paste does **not** need to say “First/Second Rak’ah” — ranges are inferred by order/time. Labels are always `Surah Al-Fatiha & …`.

## Sound and shape

- **Fade sound in and out** (on): 0.3s at the start and end of each clip
- **Between rak’ahs**: short fade (default), crossfade (0.4s, picture too) or hard cut
- **Shape**: same as the video, 9:16 (crops the sides) or 16:9 (adds bars)
- **Also save MP3**: 320 kbps, next to the MP4

The page remembers these. Tab 2 shows how far **Until next sound** moved each end.

## Settings

**⚙ Settings** holds what used to be fixed in the code. It applies to new cuts and re-cuts, not to clips you already made.

- **Reciters**: any short name (`Shamsaan`, `Al-Sudais`) becomes the full name in titles and descriptions
- **Default place**: used when neither the title nor the summary names one
- **Description** and **hashtags**: templates with fields such as `{surah}` and `{reciter}`; a line whose reciter, date or notes are unknown is left out

Saved in `config/quran_presets.json`, which you can commit. Until you save, the defaults in `tools/quran_clips/presets.py` apply.

## Publishing

On tab 2, edit the title and description (**Save edits** also updates the `.txt` files), then **Upload as private draft**. Nothing is public until you publish it in YouTube Studio, and a clip is never uploaded twice. It needs the one-time setup in `tools/yt_upload_SETUP.md`; until then the button is off and says why.

The server only answers pages opened from this computer, because it can read local videos and upload to YouTube.

## Export quality

Exports keep the **source resolution** (including 4K). Video is frame-accurately re-encoded at CRF 16; audio is copied when there are no fades, else re-encoded as 320 kbps AAC. Multi-rak’ah stitches encode **once** from the source — no 1920px downscale and no double encode.

## Start

From repo root (venv):

```bash
venv\Scripts\python tools\quran_clips\server.py
```

## Example paste

```
This video features the 'Isha prayer performed on October 11, 2024, at the
Grand Mosque in Makkah, led by Sheikh Waleed Al-Shamsaan.

* Adhan and Iqamah: … (0:00 - 0:42) …
* First Rak'ah: … Surah Adh-Dhariyat (2:06 - 3:36) followed by Ruku …
* Second Rak'ah: … further verses (5:34 - 6:54) followed by Ruku …
* Third and Fourth Rak'ahs: … ending with the Taslim.
```

→ same Surah, so **one clip**: Al-Fatiha (first rak’ah if listed, else the next) plus every Surah window, stitched. Four-segment pastes (Fatiha + Surah × 4) keep all four rak’ahs. Different Surahs auto-split **by Surah** (consecutive rak’ahs of the same Surah are combined — e.g. Al-Anfal in 3rd + 4th → one clip). The clip-mode control overrides either way.
