"""Fake checkpoint files for the local-camera tests: headers, no weights."""
from __future__ import annotations

import json
import struct


#: What a whole SDXL checkpoint is told by: its full-size UNet, both text encoders
#: and its VAE. The first is the UNet's way in.
SDXL_KEYS = ["model.diffusion_model.input_blocks.0.0.weight",
             "model.diffusion_model.middle_block.1.transformer_blocks.9.attn1.to_q.weight",
             "conditioner.embedders.0.transformer.x", "conditioner.embedders.1.model.x",
             "first_stage_model.decoder.conv_in.weight"]


def write_safetensors_header(path, keys, metadata=None, shapes=None):
    """A real safetensors header (8-byte length + JSON) with no tensor data —
    which is all the sniffing and the metadata reads ever look at. `shapes`
    gives chosen tensors a shape other than [1]."""
    shapes = shapes or {}
    header = {k: {"dtype": "F32", "shape": shapes.get(k, [1]), "data_offsets": [0, 4]}
              for k in keys}
    if metadata is not None:
        header["__metadata__"] = metadata
    blob = json.dumps(header).encode()
    path.write_bytes(struct.pack("<Q", len(blob)) + blob + b"\x00" * 4)
    return path
