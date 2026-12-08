"""Stage 1 student-role check: French (Quebec) titles and the common 'Intership' typo."""
from app.services.gatekeeper import is_student_role


def test_french_and_typo_titles_are_student_roles():
    assert is_student_role("Stagiaire en ingénierie Vérification et test 1", "")
    assert is_student_role("Stagiaire, SAC pour les Systèmes de la Cabines et Avioniques", "")
    assert is_student_role("Stagiaire en Conception électrique / Electrical Designer Intership", "")
    assert is_student_role("Stage automatisation industrielle", "")


def test_stage_in_description_alone_does_not_count():
    assert not is_student_role("Firmware Engineer", "Join an early stage startup building sensors.")
    assert not is_student_role("Caretaker/Maintenance", "")
