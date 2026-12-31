from __future__ import annotations

from .specs_adults import alumni_spec, mentor_spec, parent_spec, volunteer_spec
from .specs_attendance import attendance_spec
from .specs_background_checks import background_check_spec
from .specs_enrollments import enrollment_spec
from .specs_relationships import relationship_spec
from .specs_schools import school_spec
from .specs_students import student_spec
from .specs_teams import team_spec


def get_import_specs():
    return [
        student_spec(),
        parent_spec(),
        mentor_spec(),
        alumni_spec(),
        volunteer_spec(),
        relationship_spec(),
        school_spec(),
        team_spec(),
        enrollment_spec(),
        background_check_spec(),
        attendance_spec(),
    ]


def get_import_spec(key: str):
    for spec in get_import_specs():
        if spec.key == key:
            return spec
    return None
