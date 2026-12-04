"""Self-contained character registry, card parser, and storage core."""

from .card import (
    CardLimits,
    CardParseError,
    PNGCardParser,
    ParsedCard,
    card_fields,
    parse_png_card,
)
from .importer import (
    CharacterImportError,
    CharacterImporter,
    import_character_card,
)
from .connections import ConnectionProfile, ConnectionProfiles
from .overrides import CharacterConnection, Override
from .archive import list_archives, parse_archive_name
from .clone import CharacterCloneError, clone_character
from .creator import create_character, create_from_dict, template_draft
from .exporter import (
    ExportOptions,
    ExportResult,
    build_export,
    preview_export,
)
from .privacy import PRIVATE_SOUL_FILES, CardExportError
from .soulfiles import SoulPrivacyError, SoulReader, parse_md, split_sections
from .studio import Draft, apply_draft, read_draft
from .defaults import (
    DEFAULT_PORTRAIT_NAME,
    default_portrait_bytes,
    install_default_portrait,
)
from .models import (
    BodyBinding,
    CharacterPaths,
    CharacterRecord,
    ConnectionBinding,
    DisplayMetadata,
    LifecycleFlags,
    LoopSwitches,
    ModelBinding,
    ResidenceBinding,
    VoiceBinding,
    new_character_id,
    normalize_tags,
)
from .registry import (
    REGISTRY_SCHEMA_VERSION,
    CharacterRegistry,
    atomic_write_bytes,
    atomic_write_json,
)

__all__ = [
    "BodyBinding",
    "CardExportError",
    "CardLimits",
    "CardParseError",
    "Draft",
    "ExportOptions",
    "ExportResult",
    "PRIVATE_SOUL_FILES",
    "SoulPrivacyError",
    "SoulReader",
    "apply_draft",
    "build_export",
    "CharacterCloneError",
    "clone_character",
    "create_character",
    "create_from_dict",
    "list_archives",
    "parse_archive_name",
    "parse_md",
    "preview_export",
    "read_draft",
    "split_sections",
    "template_draft",
    "CharacterConnection",
    "CharacterImportError",
    "CharacterImporter",
    "CharacterPaths",
    "CharacterRecord",
    "CharacterRegistry",
    "ConnectionBinding",
    "ConnectionProfile",
    "ConnectionProfiles",
    "DEFAULT_PORTRAIT_NAME",
    "DisplayMetadata",
    "LifecycleFlags",
    "LoopSwitches",
    "ModelBinding",
    "Override",
    "PNGCardParser",
    "ParsedCard",
    "REGISTRY_SCHEMA_VERSION",
    "ResidenceBinding",
    "VoiceBinding",
    "atomic_write_bytes",
    "atomic_write_json",
    "card_fields",
    "default_portrait_bytes",
    "import_character_card",
    "install_default_portrait",
    "new_character_id",
    "normalize_tags",
    "parse_png_card",
]
