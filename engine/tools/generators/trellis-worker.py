#!/usr/bin/env python
"""Turns one reference image into a textured GLB with Microsoft TRELLIS (MIT License).

Run it with a Python environment that has TRELLIS and its dependencies installed. It prints one
JSON object per line, so the engine can follow it:

    {"stage": "generate", "progress": 0.25}
    {"done": "/path/out.glb", "faces": 15420, "seconds": 28.4}

and, on failure, {"error": {"code": "...", "message": "..."}} with a non-zero exit status.

Also supports `--batch <jobs.json>` (a list of `{image, output, seed?}` entries) so multiple props
can be generated in a single pipeline load.

Microsoft TRELLIS is under the MIT License (no territorial restrictions).
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault('ATTN_BACKEND', 'xformers')
os.environ.setdefault('SPCONV_ALGO', 'native')


def say(**fields):
    print(json.dumps(fields), flush=True)


def _patch_xformers_for_blackwell():
    """Force xformers CUTLASS kernel on sm_120 (RTX 50-series) so it doesn't pick sm_90 FA3."""
    if os.environ.get('ATTN_BACKEND') != 'xformers':
        return
    try:
        import xformers.ops as xops
        from xformers.ops.fmha import cutlass as xops_cutlass
    except ImportError:
        return
    cutlass_op = (xops_cutlass.FwOp, xops_cutlass.BwOp)
    orig_mea = xops.memory_efficient_attention

    def _mea_force_cutlass(query, key=None, value=None, attn_bias=None, *args, **kwargs):
        kwargs.setdefault('op', cutlass_op)
        return orig_mea(query, key, value, attn_bias, *args, **kwargs)

    xops.memory_efficient_attention = _mea_force_cutlass


def _run_staged(pipeline, torch, image, seed: int):
    """Run TRELLIS stages while moving inactive submodels off GPU to keep peak VRAM low."""
    # Pipeline.device inspects the first model in self.models; pin it to cuda while we stage models.
    cls = type(pipeline)
    if not getattr(cls, '_yuri3d_cuda_device_patched', False):
        cls.device = property(lambda self: torch.device('cuda'))
        cls._yuri3d_cuda_device_patched = True
    models = pipeline.models
    for m in models.values():
        m.cpu()
    torch.cuda.empty_cache()

    image = pipeline.preprocess_image(image)

    models['image_cond_model'].cuda()
    cond = pipeline.get_cond([image])
    models['image_cond_model'].cpu()
    torch.cuda.empty_cache()

    torch.manual_seed(seed)
    models['sparse_structure_flow_model'].cuda()
    models['sparse_structure_decoder'].cuda()
    coords = pipeline.sample_sparse_structure(cond, 1)
    models['sparse_structure_flow_model'].cpu()
    models['sparse_structure_decoder'].cpu()
    torch.cuda.empty_cache()

    models['slat_flow_model'].cuda()
    slat = pipeline.sample_slat(cond, coords)
    models['slat_flow_model'].cpu()
    torch.cuda.empty_cache()

    models['slat_decoder_gs'].cuda()
    gs = pipeline.decode_slat(slat, ['gaussian'])['gaussian']
    models['slat_decoder_gs'].cpu()
    torch.cuda.empty_cache()

    models['slat_decoder_mesh'].cuda()
    mesh = pipeline.decode_slat(slat, ['mesh'])['mesh']
    models['slat_decoder_mesh'].cpu()
    torch.cuda.empty_cache()

    return {'gaussian': gs, 'mesh': mesh}


def _generate_one(pipeline, postprocessing_utils, Image, torch, *, image_path: str, output_path: str,
                  target_faces: int, texture_size: int, seed: int, max_faces: int = 19500):
    started = time.time()
    image = Image.open(image_path).convert('RGB')
    say(stage='generate', progress=0.25, image=image_path)
    with torch.no_grad():
        outputs = _run_staged(pipeline, torch, image, seed)
    raw_faces = int(outputs['mesh'][0].faces.shape[0])
    # Compute simplification ratio from raw triangle count so the output stays under budget.
    simplify = 0.0 if raw_faces <= target_faces else max(0.0, min(0.995, 1.0 - (target_faces / raw_faces)))
    say(stage='bake', progress=0.6, raw_faces=raw_faces, simplify=round(simplify, 4))
    mesh = postprocessing_utils.to_glb(
        outputs['gaussian'][0],
        outputs['mesh'][0],
        simplify=simplify,
        texture_size=texture_size,
        verbose=False,
    )
    # Guard against hole-filling nudging the face count above the 20k engine prop budget.
    if len(mesh.faces) > max_faces:
        tight_target = max(1000, int(target_faces * 0.72))
        tight_simplify = max(0.0, min(0.995, 1.0 - (tight_target / raw_faces)))
        say(stage='rebake', progress=0.8, faces=int(len(mesh.faces)), simplify=round(tight_simplify, 4))
        mesh = postprocessing_utils.to_glb(
            outputs['gaussian'][0],
            outputs['mesh'][0],
            simplify=tight_simplify,
            texture_size=texture_size,
            verbose=False,
        )
    # Stand lowest point on y = 0 so the asset sits cleanly on the ground at placement.
    if mesh.bounds is not None:
        mesh.vertices[:, 1] -= mesh.bounds[0, 1]
    # Explicitly mark materials non-metallic (glTF 2.0 defaults omitted metallicFactor to 1.0).
    if hasattr(mesh, 'visual') and hasattr(mesh.visual, 'material') and mesh.visual.material is not None:
        mesh.visual.material.metallicFactor = 0.0
    say(stage='export', progress=0.95)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Include smooth vertex normals so Three.js shades curved furniture smoothly rather than flat.
    mesh.export(str(out), include_normals=True)
    return int(len(mesh.faces)), round(time.time() - started, 1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--image', help='Single input reference image')
    parser.add_argument('--output', help='Single output GLB path')
    parser.add_argument('--batch', help='JSON file of [{image, output, seed?}, ...] entries')
    parser.add_argument('--model', default='microsoft/TRELLIS-image-large')
    parser.add_argument('--faces', type=int, default=16000, help='Target triangle count (kept below 20k budget)')
    parser.add_argument('--texture-size', type=int, default=1024)
    parser.add_argument('--seed', type=int, default=1)
    args = parser.parse_args()

    if not args.batch and (not args.image or not args.output):
        say(error={'code': 'BAD_PARAMS', 'message': 'Pass --image and --output, or --batch <file>'})
        return 2

    _patch_xformers_for_blackwell()

    try:
        import torch
        from PIL import Image
        from trellis.pipelines import TrellisImageTo3DPipeline
        from trellis.utils import postprocessing_utils
    except ImportError as error:
        say(error={'code': 'GENERATOR_UNAVAILABLE', 'message': f'TRELLIS is not installed in this Python: {error}'})
        return 3
    if not torch.cuda.is_available():
        say(error={'code': 'GENERATOR_UNAVAILABLE', 'message': 'No CUDA GPU is available'})
        return 3

    say(stage='load', progress=0.05)
    pipeline = TrellisImageTo3DPipeline.from_pretrained(args.model)

    if args.batch:
        jobs = json.loads(Path(args.batch).read_text(encoding='utf-8'))
        results = []
        for idx, job in enumerate(jobs):
            out_path = job['output']
            if job.get('skip_existing') and Path(out_path).is_file():
                say(stage='skip', index=idx, total=len(jobs), output=out_path)
                results.append({'output': out_path, 'skipped': True})
                continue
            faces, seconds = _generate_one(
                pipeline, postprocessing_utils, Image, torch,
                image_path=job['image'],
                output_path=out_path,
                target_faces=int(job.get('faces', args.faces)),
                texture_size=int(job.get('texture_size', args.texture_size)),
                seed=int(job.get('seed', args.seed)),
            )
            torch.cuda.empty_cache()
            say(done=out_path, index=idx + 1, total=len(jobs), faces=faces, seconds=seconds)
            results.append({'output': out_path, 'faces': faces, 'seconds': seconds})
        say(batch_done=len(results))
        return 0

    faces, seconds = _generate_one(
        pipeline, postprocessing_utils, Image, torch,
        image_path=args.image,
        output_path=args.output,
        target_faces=args.faces,
        texture_size=args.texture_size,
        seed=args.seed,
    )
    say(done=args.output, faces=faces, seconds=seconds)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:  # Reported as data, so the engine can show it.
        say(error={'code': 'GENERATION_FAILED', 'message': f'{type(error).__name__}: {error}'})
        sys.exit(1)
