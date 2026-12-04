# Deadlock HUD match-clock OCR samples

Collected 2026-11-28. All six are real player screenshots from the Steam Community
"Most Recent" screenshot feed for app 1422450 (Deadlock). The two I checked
(sample_1, sample_6) show an upload date of 28 Nov 2026, so they were taken on or
very near the installed build 6882 (Nov 27 2026). The images are untouched
originals from `images.steamusercontent.com`.

I read every clock below myself from enlarged crops. Bounding boxes are in **pixels
of the original image**, given as `(x0, y0, x1, y1)` with x1/y1 exclusive. They
cover the bright glyph pixels of the clock text only. The "pill" is the rounded
translucent background box behind the text.

| file | source (Steam page) | resolution | clock text | text bbox | pill bbox (approx.) | notes |
|---|---|---|---|---|---|---|
| sample_1.jpg | https://steamcommunity.com/sharedfiles/filedetails/?id=3847317473 | 1920x1080 | `40:43` | (941, 20, 979, 28) | (917, 8, 1005, 39) | Normal standard 6v6 match, player alive, dark pill. Russian client. Uploaded 28 Nov 2026 04:54. |
| sample_2.jpg | https://steamcommunity.com/sharedfiles/filedetails/?id=3847337089 | 1920x1080 | `5:27` | (946, 20, 975, 28) | (917, 8, 1005, 39) | Single-digit minutes, so the text is narrower but stays centred at x=960. One top-bar portrait has a "ПАУЗА" (paused) tag. |
| sample_3.jpg | https://steamcommunity.com/sharedfiles/filedetails/?id=3847312378 | 1920x1080 | `30:07` | (941, 28, 979, 36) | (917, 16, 1005, 47) | **Dead, spectating a teammate** ("Respawn in: 16", "SPECTATING"). There is an orange frame border and the whole top bar is shifted **down 8 px** (CSS `.spec_mode CitadelHudTopBar{margin-top:8px}`). The pill is tinted green/teal by the scene behind it. A small "0:58" mid-boss/rejuvenator timer label sits below the soul bar at about (1020,138) (approximate). |
| sample_4.jpg | https://steamcommunity.com/sharedfiles/filedetails/?id=3847346177 | 2560x1600 (16:10) | `21:39` | (1251, 28, 1309, 41) | (1213, 12, 1345, 56) | Shows the HUD scaling with screen height: 1600/1080 = 1.48x the 1080p geometry, and it stays centred at x=1280. One portrait has a "PAUSED" tag. English client. |
| sample_5.jpg | https://steamcommunity.com/sharedfiles/filedetails/?id=3847358608 | 1920x1080 | `47:02`, plus a second timer `2:58` in the same pill | main (941, 19, 979, 28); second (1012, 21, 1039, 31) | blue pill about (915, 8, 1061, 39), extended to the right | End of match (victory banner "胜利", Chinese client) with the **scoreboard open**, and the clock is still visible. The pill is blue and extended with a second `2:58` timer and an icon. I don't know what that second timer is; it may be a post-game or concede countdown. A small "2:05" mid-boss timer label is below. Use this as an edge case: OCR must use only the left/centred token. |
| sample_6.jpg | https://steamcommunity.com/sharedfiles/filedetails/?id=3847308479 | 1920x1080 | `2:51` | (943, 19, 976, 29) | (908, 6, 1012, 41) | **Street Brawl mode (negative example).** It has a red pill (TimeCritical style) and "ROUND 3" plus round pips under the clock, and no team soul bars. This clock is a round timer, not the standard-match clock, so the overlay should detect the "ROUND" label or the missing soul bars and disable itself. Uploaded 28 Nov 2026 04:37. |

## Geometry rule derived from samples + game files (build 6882)

The 1080p reference comes from `panorama/styles/citadel_hud_top_bar.vcss_c` in
`pak01_dir.vpk`. Panorama px are 1080p-reference units that scale by `screen_height/1080`.

- `.GameClock`: horizontally centred, top-aligned, `margin-top: 8px`, `padding: 5px`,
  `background-color: #00000090` with world-blur, `border-radius: 5px`.
- `.GameTime`: `font-size: 14px`, `width: 80px`, `height: 20px`, `padding: 2px 10px`,
  `margin-top: 1px`, `font-weight: semi-bold`, `font-family: numericBlock`,
  `color: offWhite&90` (offWhite = #FFEFD7 at 90% opacity).
  numericBlock = "MingLiu, VALVEPulp, …", and fonts.conf maps MingLiu to VALVEPulp,
  so the font is VALVE Pulp.
- At 1080p this predicts a 90x31 px pill at (915..1005, 8..39). That matches the
  measured pill in samples 1 and 2.
- Suggested OCR ROI at any 16:9 or 16:10 resolution, with s = H/1080:
  x = W/2 ± 60*s, y = 4*s .. 52*s. This covers the +8 px spectator shift in sample 3.
- Measured glyph colour is about RGB(195-210, 192-200, 180-190): cream/off-white on
  a dark translucent pill. The pill's tint changes with the scene behind it (teal,
  blue, brown).
