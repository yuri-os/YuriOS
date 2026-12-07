# Third-Party Notices

- Three.js 0.185.1, MIT License: <https://github.com/mrdoob/three.js>
- `@pixiv/three-vrm` 3.5.5, MIT License: <https://github.com/pixiv/three-vrm>
- `@pixiv/three-vrm-animation` 3.5.5, MIT License: <https://github.com/pixiv/three-vrm>
- `@dimforge/rapier3d-compat` (Rapier physics), Apache-2.0 License: <https://github.com/dimforge/rapier.js>
- `@sinclair/typebox`, MIT License: <https://github.com/sinclairzx81/typebox>
- `ws`, MIT License: <https://github.com/websockets/ws>
- Kokoro-82M, Apache-2.0 model and software: <https://huggingface.co/hexgrad/Kokoro-82M>
- `AvatarSample_B`, VRoid Project sample model: <https://hub.vroid.com/en/characters/7932226027492445209/models/3535390362223210114>
- `idle.vrma` (the idle animation clip), from pixiv Inc.'s `ChatVRM` reference implementation
  (`public/idle_loop.vrma`, byte-identical, sha256 `ace95ba6dcc0bdf2ed1081c002332b4184441117c8d543b6f642b3d2c5cf99be`),
  MIT License, Copyright (c) 2023 pixiv Inc.: <https://github.com/pixiv/ChatVRM>

## 3D World Engine assets (`engine/`)

Full per-file provenance and hashes live in `engine/examples/m0-fixture/assets/CREDITS.md` and `sources.json`:

- **Starter VRM fixtures:**
  - `victoria.vrm`, `darkness.vrm`, `vita.vrm` — pixiv Inc. / VRoid Project, CC0 1.0 (as stated in file metadata).
  - `seed-san.vrm` — VirtualCast, Inc., [VRM Public License 1.0](https://vrm.dev/licenses/1.0/) (credit required).
  - `avatar-sample-d.vrm` — pixiv VRoid Project / yomox9, [VRM Public License 1.0](https://vrm.dev/licenses/1.0/).
  - `yuri-r20.vrm` — derived from VRoid Hub models under VRoid Hub conditions of use (see `engine/examples/m0-fixture/assets/CREDITS.md`).
- **Motion clips:** `walk.vrma`, `run.vrma`, `interact.vrma` — Quaternius [Universal Animation Library](https://opengameart.org/content/universal-animation-library), CC0 1.0.
- **Starter CC0 furniture:** `runtime/cc0/kenney-furniture/*.glb` — Kenney [Furniture Kit](https://kenney.nl/assets/furniture-kit), CC0 1.0.
- **Generated furniture & textures:**
  - Textures and reference pictures generated with Qwen-Image (Apache-2.0) or drawn in code (Apache-2.0).
  - Apartment and high-rise furniture GLBs regenerated with **Microsoft TRELLIS** (`microsoft/TRELLIS-image-large`), MIT License: <https://github.com/microsoft/TRELLIS/blob/main/LICENSE>.
- **Imported real-world map data (`hong-kong`, `new-york`, `hallstatt`):**
  - **Map data:** © OpenStreetMap contributors, under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/), served as vector tiles by [OpenFreeMap](https://openfreemap.org) in the OpenMapTiles schema (© OpenMapTiles). Derived map databases remain under the ODbL.
  - **Elevation data:** [Terrain Tiles](https://registry.opendata.aws/terrain-tiles/) on AWS Open Data (Mapzen / Tilezen joerd: SRTM, GMTED2010, ETOPO1, EU-DEM, NED; European datasets include "Produced using Copernicus data and information funded by the European Union - EU-DEM layers").

Review a model's own license before loading or redistributing it.

## User-supplied image checkpoints (`SELFIE_BACKEND=diffusers`)

No image-generation weights are shipped with this repository. With the local
`diffusers` forge backend, the user downloads an SDXL checkpoint themselves
(e.g. an Illustrious-lineage model such as the [Pie Models](https://civitai.com/models/1593793/pie-models)
family from Civitai; Illustrious itself is by [OnomaAI](https://civitai.com/ecosystems/illustrious)).
Each checkpoint is governed by its own license as published on its download
page — review it before use, and never redistribute the weights from this repo.

The same knob also loads a user-supplied **Krea 2** checkpoint (detected from
the file, rendered by the `krea2` backend). Two further parties are involved,
and neither is redistributed here:

- `comfy-kitchen`, Apache-2.0, Copyright (c) Comfy Org: <https://pypi.org/project/comfy-kitchen>
  — the INT4 "ConvRot W4A4" tensor layout and its GEMM, installed with the
  `forge-krea2` extra.
- The text encoder and VAE are fetched at first render from
  [`krea/Krea-2-Raw`](https://huggingface.co/krea/Krea-2-Raw), a **gated** repo
  under Krea's own licence (accept it on that page, then `huggingface-cli
  login`). Krea 2 weights — including any community quantization of them —
  carry that licence and its distribution restrictions. Review it before use.

It also loads a user-supplied **Anima** checkpoint (detected from the file,
rendered by the `anima` backend). Its text encoder, tokenizers and VAE are
fetched at first render from
[`circlestone-labs/Anima-Base-v1.0-Diffusers`](https://huggingface.co/circlestone-labs/Anima-Base-v1.0-Diffusers)
and are not redistributed here. Anima weights carry CircleStone Labs' own
licence, which limits the model to non-commercial use — review it on
[the model card](https://huggingface.co/circlestone-labs/Anima) before use.
