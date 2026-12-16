# Product capture list

Use a clean instance and the repository's [retail sample](../../samples/retail/README.md) with synthetic data. Build a single Retail analytics Workspace for consistent object names and progression. Hide account details, provider keys, connection settings and any sampled personal values. Keep the app's default zoom and capture consistent desktop framing.

All paths are relative to `site/`. Each slot has a labeled placeholder with the ID listed below. Use the specified dimensions or the same aspect ratio.

| Slot ID | Page | Screen and framing | Demo data and action | Size | File name |
|---|---|---|---|---|---|
| workspace | Home | Workspace overview, with navigation and the project stages visible | Retail analytics, with POS and E-commerce connected and Staging set up | 1440 × 900 | `assets/captures/workspace.webp` |
| sources | Platform | Source schema and table detail or profile | POS receipts and receipt lines, with schema or populated stats visible | 1440 × 900 | `assets/captures/sources.webp` |
| model | Platform | Core → Model → Diagram | Retail sales fact, date dimension and store dimension after modeling | 1440 × 900 | `assets/captures/model.webp` |
| lineage | Platform | Data Warehouse → Lineage | Trace a measure from the Core fact back through Staging to POS; show the path change after selecting a node | 1440 × 900, 8–12 s | `assets/captures/lineage.mp4` |
| assistant | DAWAM Intelligence | Assistant alongside Core → Mappings, then the Suggested view | Request a Core mapping draft for the retail fact, show job progress, open a proposal for inspection | 1440 × 900, 10–15 s | `assets/captures/assistant.mp4` |
| change | Change management | Staging → Mappings → Source changes and its impact sheet | Snapshot a synthetic column rename for a field with downstream mappings, reconcile if needed, inspect and accept the change, then show a rewritten mapping | 1440 × 900, 10–15 s | `assets/captures/change.mp4` |

Use WebP stills and silent, compressed H.264 MP4 loops. Keep the relevant control and its label inside the frame for the walkthrough highlight. When adding a still, use an intrinsic size and useful alt text. When adding a video, give it a local poster and native controls with `preload="none"`. The walkthrough captions explain each clip's action in text. Leave video playback user-initiated.
