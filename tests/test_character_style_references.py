import uuid

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import character_style_references as library
from app.db import Base
from app.handlers import handlers_state_scene as handlers
from app.models import Character, CharacterStyleReference, Project, ProjectCharacter


def test_approved_identity_reuses_only_the_matching_project_style(monkeypatch, tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    monkeypatch.setattr(library, "SessionLocal", factory)
    monkeypatch.setenv("SCENE_MEDIA_ARTIFACTS_DIR", str(tmp_path / "media"))
    identity = tmp_path / "identity.png"
    identity.write_bytes(b"original vasya")
    ref = tmp_path / "puppet.png"
    ref.write_bytes(b"approved puppet")
    project_id = uuid.uuid4()
    character_id = uuid.uuid4()
    with factory.begin() as db:
        db.add(Project(id=project_id, slug="discipline", title="Дисциплина"))
        db.add(Character(id=character_id, name="Василий", default_asset_uri=identity.as_uri()))
        db.add(ProjectCharacter(project_id=project_id, character_id=character_id))
    hero = {
        "id": f"character_{character_id.hex}", "requires_reference": True, "age_stage": "adult",
        "asset_uri": identity.as_uri(), "description": "Василий", "reference_prompt": "Горчичный свитер",
    }
    assert library.save_character_style_reference("discipline", hero, "crafted_puppet_miniature", ref)
    session = {"selected_project_key": "discipline", "story_visual_style": "crafted_puppet_miniature",
               "story_character_bible": [hero]}
    handlers._reuse_approved_story_character_references(session)
    record = session["story_character_references"][hero["id"]]
    assert handlers._next_story_character_index(session) is None
    assert record["approved"]
    assert record["selected_path"] != str(ref)
    assert library.approved_character_style_references("discipline", "painted_fairytale") == {}
    assert library.approved_character_style_references("another-project", "crafted_puppet_miniature") == {}

    session["story_character_references"] = {hero["id"]: {"selected_path": str(ref), "approved": False,
                                                          "story_visual_style_key": "crafted_puppet_miniature"}}
    handlers._reuse_approved_story_character_references(session)
    assert not session["story_character_references"][hero["id"]]["approved"]
    with factory() as db:
        assert db.query(CharacterStyleReference).count() == 1


def test_character_approval_keyboard_keeps_previous_step_and_hides_start_over():
    keyboard = handlers._story_character_approval_markup().keyboard
    texts = [button.text for row in keyboard for button in row]
    assert "Предыдущий шаг" in texts
    assert "В начало" not in texts
