"""Approved visual references belonging to project characters."""

from pathlib import Path
from uuid import uuid4

from sqlalchemy import select

from .db import SessionLocal
from .media_file_store import image_file_extension, local_path_from_media_uri, media_file_uri, store_project_artifact_media
from .models import Character, CharacterStyleReference, Project, ProjectCharacter


def _project_cast(project_slug):
    return (
        select(Character, ProjectCharacter)
        .join(ProjectCharacter, ProjectCharacter.character_id == Character.id)
        .join(Project, Project.id == ProjectCharacter.project_id)
        .where(Project.slug == project_slug, Character.is_active.is_(True))
    )


def _character_key(character):
    from .story_generation import _story_character_id

    return _story_character_id(character.canonical_key or f"character_{character.id.hex}")


def approved_character_style_references(project_slug, style_key):
    """Return available local files indexed by stable character key and source portrait."""
    with SessionLocal() as db:
        rows = db.execute(
            _project_cast(project_slug).add_columns(CharacterStyleReference)
            .join(CharacterStyleReference,
                  (CharacterStyleReference.project_id == ProjectCharacter.project_id)
                  & (CharacterStyleReference.character_id == ProjectCharacter.character_id))
            .where(CharacterStyleReference.style_key == style_key)
        )
        references = {}
        for character, link, approved in rows:
            source = str(link.asset_uri or character.default_asset_uri or "").strip()
            path = local_path_from_media_uri(approved.reference_uri)
            if source == approved.source_asset_uri and path is not None and path.is_file():
                references[(_character_key(character), source)] = str(path)
        return references


def save_character_style_reference(project_slug, subject, style_key, selected_path):
    """Save an approval for a stable project identity and leave earlier reference files intact."""
    source = str(subject.get("asset_uri") or "").strip()
    if not project_slug or not source or subject.get("entity_type") == "prop":
        return False
    if str(subject.get("age_stage") or "adult") not in {"adult", "current", "none"}:
        return False
    with SessionLocal() as db, db.begin():
        cast = db.execute(_project_cast(project_slug).with_for_update(of=ProjectCharacter))
        for character, link in cast:
            if _character_key(character) != subject.get("id") or source != str(link.asset_uri or character.default_asset_uri or "").strip():
                continue
            key = (link.project_id, link.character_id, style_key)
            approval = db.get(CharacterStyleReference, key)
            path = Path(selected_path).resolve()
            if approval is not None and approval.reference_uri == media_file_uri(path):
                return True
            payload = path.read_bytes()
            if not payload:
                raise ValueError("Пустой файл выбранного образа.")
            project_directory = path.parent
            if project_directory.name == "character_style_references" and project_directory.parent.name == str(link.project_id):
                reference_uri = media_file_uri(path)
            else:
                reference_uri = store_project_artifact_media(
                    project_id=link.project_id, category="character_style_references", artifact_id=uuid4(),
                    data=payload, extension=image_file_extension(payload),
                )
            if approval is None:
                db.add(CharacterStyleReference(
                    project_id=link.project_id, character_id=link.character_id, style_key=style_key,
                    source_asset_uri=source, reference_uri=reference_uri,
                ))
            else:
                approval.source_asset_uri = source
                approval.reference_uri = reference_uri
            return True
    return False
