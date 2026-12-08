# Tools conversion — isolated media implementation

Status: partial implementation only. This module is not exposed by HTTP, the FIFO
or the UI yet. Do not treat it as a deployed Tools feature.

The conversion core is adapted from the isolated media module at main cd8a946;
the active branch remains Storage V2. It uses the active branch's local-only
probe and FFmpeg runner, including the kernel file-size cap. The caller must
hold a Storage V2 reservation and supply its byte ceiling; the Pillow output
wrapper also enforces that ceiling. The caller owns typed paths, locks, safe
publication, registry handoff, deletion, authorization and durable job state.
Input is never deleted by the media primitives. No ordinary FO profile changes.

Selected resolution is an aspect-ratio-preserving bounding box, no enlargement
for photos. Transparent pixels become white for formats without alpha.
Encoders and muxers are detected from the installed FFmpeg. No tests run yet.

Remaining integration: typed temporary categories and ownership, manifest and
durable admission, shared FIFO, upload center, account lifecycle, archive cache,
cleanup, API, UI, retention settings, migrations and full diff review.
