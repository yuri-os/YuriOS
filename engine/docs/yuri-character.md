# How Yuri was made, and how to make her again

Yuri is the character `yuri` of the fixture project. Her model is `examples/m0-fixture/assets/runtime/yuri-r20.vrm` (asset `vrm.yuri-r20`, VRM 0.x, 90,547 triangles, 1.66 m tall). This document says where the model came from, how it got into the engine, and what to do to improve her or to make another character the same way.

The engine does not build models. Yuri's geometry was made by a separate project of Blender scripts, **YuriCharacterGeneration**. The engine took over everything after the model: her look, physics, outfit, performance and animations, which are edited in the [character studio](characters.md).

| To change | Work in | Then |
| --- | --- | --- |
| Skin shading, lights, spring feel, which pieces she has on, personality, custom animations | The studio | **Save**, or **Save as a new version** |
| How she moves and behaves: walk, gestures, face, lip sync, reactions | `packages/adapters/companion/src/` | Run `tests/integration/character-studio.test.ts`, look in the studio |
| Her shape, clothes, textures, bones or springs in the file | YuriCharacterGeneration, with Blender | [Bring the new model in](#bring-in-a-new-model) as her next version |

## How the model was built

The scripts are copied in [`docs/yuri-recipe/`](yuri-recipe/README.md) so the method stays with the engine. They run in the YuriCharacterGeneration project, which also holds the base model, the textures and the checks' data. `GENERATION-README.md` and `GENERATION-CLAUDE.md` in that folder are that project's own descriptions and are the detailed reference.

Everything runs headless in Blender 5.1 with the VRM add-on: `blender --factory-startup -b --python STAGE.py -- IN.vrm OUT.vrm [key=value ...]`.

```text
base model: VRoid Hub 8198873441527358294, a VRoid export (VRM 0.x)
  yuri_s1_base.py      strip the clothes, recolour hair and irises
  yuri_s1b_body.py     a complete body skin, rebuilt from a donor model (VRoid Hub 7235310966546529331)
  yuri_s1c_shape.py    proportions, face width and bust shape
  yuri_s1d_skin.py     skin tone, soft shading, painted blush and lips (prep_skin_texture.py prepares the texture)
  yuri_s2_catparts.py  cat ears, from a second donor model (VRoid Hub 5199173345941454709)
  yuri_s3_springs.py   spring bones for hair, bust and ears      = the approved bare body
  yuri_s4_outfit.py    top, shorts and belt
  complete_design.py   boots, thigh strap, tail and the tail's springs
  finish_materials.py  glTF PBR for the shorts and tail, MToon elsewhere
  check_experimental.sh  the checks
```

`build_body.sh` runs the body stages and `rebuild_experimental.sh` runs the outfit stages and the checks.

What makes the method work, in the order it matters:

1. **Start from a finished VRoid model, not from generated geometry.** Nine earlier attempts to generate the whole character were abandoned. A VRoid export already has a good rig, face morphs, hair and MToon materials. Its licence must allow modification and redistribution, and so must the licence of any model parts are taken from (Yuri's body skin and cat ears come from two donors). The author and licence stay in every model built from it.
2. **Garments are shells made from the body.** A garment starts as a copy of the skin faces under it. The copy is welded, subdivided once, pushed off the skin, cut along real edges, given thickness and painted from 3D position. It keeps the body's skin weights, so it follows the rig and the bust springs with no cloth simulation.
3. **The skin stays whole under the clothes.** Deleting covered skin lets a camera see through the model at some angles. So clothes must cover the skin geometrically, at rest and in motion.
4. **Fit against the poses she will really take.** The walk and idle are procedural code, so the outfit stage is given a file of the exact poses that code produces and adds room where a joint crease would let skin through.
5. **Boots are lofted rings widened round the real leg and foot,** and the skin inside is bound again with the boot's own weights, so foot and boot move as one.
6. **Check by what a camera sees.** `leak_check.py` looks at the skin near the clothes from twelve directions in every pose and fails if hidden skin comes into view. Skin still shows in some gesture poses; by decision that is left to the studio's "hide skin under clothing" option.
7. **Blender renders are the only headless look at the model.** `render_pose.py`, `render_detail.py` and `render_leak.py` make them. The final judgement is a person looking in a browser.

Model conventions the scripts rely on: the model faces -Y in Blender with +X her left and Z up, in metres. A VRM exported from Blender imports again with meshes turned 180° about Z, so the scripts always go through world matrices. The export keeps the four strongest bones per vertex.

## How she came into the engine

1. The built file was copied to `examples/m0-fixture/assets/runtime/yuri-r20.vrm`, with an entry in `assets/sources.json` giving its hash and source, and `npm run assets:import -- examples/m0-fixture` rebuilt the manifest. VRM files are stored with git-lfs.
2. Her terms were recorded in `assets/CREDITS.md`.
3. The viewer code of YuriCharacterGeneration (`walk.js`, `gestures.js`, `face.js`, `lipsync.js`, `companion.js`, `outfit.js`, `look.js`, `mockai.js`) was copied to `packages/adapters/companion/src/` and made general: the face rig takes a map for models that are not VRoid, the wardrobe takes its pieces from the character, and the look works without a stage. **The engine's copy is now the one to develop.** The generation project keeps its viewer because its build fits clothes against the poses that copy produces.
4. `examples/m0-fixture/characters/yuri/character.json` was written: the outfit pieces by mesh name, the "Recommended" look, the `playful` personality, two sample animations and the provenance. Version 1 was saved.
5. The scene `yuri` uses her as the player: `npm run preview -- --scene yuri`.

## Bring in a new model

After a rebuild in YuriCharacterGeneration gives a new `build/yuri_experimental.vrm`:

```sh
cp <generation>/output/v10_experimental/build/yuri_experimental.vrm examples/m0-fixture/assets/runtime/yuri-r21.vrm
sha256sum examples/m0-fixture/assets/runtime/yuri-r21.vrm
# add an entry to examples/m0-fixture/assets/sources.json: id vrm.yuri-r21, kind vrm, file, sha256, source
npm run assets:import -- examples/m0-fixture
npm run yuri3d -- character examples/m0-fixture model yuri vrm.yuri-r21 --note "Revision 21: what changed"
npm run yuri3d -- validate examples/m0-fixture
npx vitest run tests/integration/character-studio.test.ts
```

The `model` command points the character at the new asset and keeps that as her next version. Version 1 still names `vrm.yuri-r20`, so keep the old file while any version uses it. In the studio, **Replace this model with a VRM file…** does the same in one step, storing the file under `assets/runtime/imported/`.

Then check these, because they name things inside the model:

| In `character.json` | Depends on |
| --- | --- |
| `outfit.pieces.*.meshes` | Mesh names: `Outfit_Top`, `Outfit_Shorts`, `Outfit_Belt`, `Yuri_Boot_leather_mesh`, `Yuri_Rubber_sole_mesh`, `Yuri_Rib_knit_mesh`, `Yuri_Hardware_silver_mesh`, `Yuri_Tail`, `CatParts` |
| `outfit.pieces.*.covers` | The body regions the "hide skin" option removes, in `COVER` of `outfit.js`, measured on her body |
| `look` | The two `_SKIN` MToon materials |
| The tail's motion | Bones named `Yuri_Tail_*`, in `companion.js` |
| The test | Her triangle count, height and piece list in `tests/integration/character-studio.test.ts`; update them when the model changes on purpose |

Also update the model's row in `assets/CREDITS.md` and the `provenance` of the character.

## Make another version of her

**Clone this one** in the studio, or:

```sh
npm run yuri3d -- character examples/m0-fixture clone yuri --name "Yuri in winter"
```

The clone shares her model and starts with her settings. Give it another look, outfit state, personality or animations, or give it a model of its own with the `model` command. It records that it came from `yuri` and from which version.

## Make another character

1. Pick a base VRM whose licence allows what you will do with it. A VRoid export gives the full face and automatic outfit pieces. Record its terms.
2. If its body or clothes need changing, do it in Blender with the recipe's scripts as the pattern: `yuri_s4_outfit.py` for a garment made from the body, `complete_design.py` for lofted pieces and added spring chains. Change options and landmarks, not coordinates. Keep the author and licence metadata.
3. Import the VRM and make the character: **New from a VRM file…** in the studio.
4. In the studio set the look, the springs and what is worn, and save version 1.
5. If it is not a VRoid model, write `companion.faceMap` and, if its hair or skirt bones have unusual names, `companion.springGroups`. See [characters.md](characters.md#other-models).
6. If pieces should be named or grouped differently from what the studio finds, write `outfit.pieces` as Yuri's file does.
