# Gameplay footage permission (template)

Fill in, have the creator sign or confirm in writing (e-mail reply is fine), save the result
as a PDF in `assets/licenses/documents/`, and point the creator's `permission_document` in
`assets/licenses/sources.json` to it. This template is a starting point, not legal advice.
Have it reviewed if you need certainty.

---

**Creator (licensor)**
- Name:
- Channel / handle:
- Contact (e-mail):

**Channel (licensee)**
- Name / channel:
- Contact (e-mail):

**Footage covered**
- Description / file names:
- Recorded by the creator: yes / no
- The creator confirms they have the right to grant this permission: yes / no

**Permitted use**
- Platforms: TikTok / YouTube Shorts / Instagram Reels / other: ______
- Monetized videos allowed: yes / no
- Editing allowed (cutting, cropping to 9:16, zoom, colour grade, subtitles, overlays): yes / no
- Exclusive: no
- Valid from: ______  until: ______ (or "until revoked in writing")
- Revocation: the creator may revoke permission for **future** videos at any time by written notice.

**Credit**
- Required credit text (e.g. `Gameplay: @handle`):
- Where: video caption (always) / on screen (optional)

**Signatures**
- Creator: __________________  Date: __________
- Channel: __________________  Date: __________

---

Matching `sources.json` entry:

```json
"creator_handle": {
  "name": "Gameplay by @handle",
  "owner": "Creator Name (@handle)",
  "contact": "creator@example.com",
  "kinds": ["gameplay"],
  "folders": ["assets/gameplay/creators/handle"],
  "license": "written permission",
  "status": "approved",
  "commercial_use": true,
  "monetization": true,
  "modification": true,
  "requires_permission_document": true,
  "permission_document": "assets/licenses/documents/handle_permission.pdf",
  "permission_date": "2026-12-01",
  "valid_until": null,
  "platforms": ["tiktok"],
  "attribution": {"required": true, "text": "Gameplay: @handle", "asset_link": "optional"}
}
```
