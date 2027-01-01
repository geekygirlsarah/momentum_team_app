from django import template
from django.forms import widgets
from django.utils.html import format_html, format_html_join

from programs.utils import get_contrast_color

register = template.Library()


@register.filter
def contrast_color(value):
    """
    Returns 'black' or 'white' based on the contrast of the input hex color.
    Usage: {{ team.color|contrast_color }}
    """
    return get_contrast_color(value)


@register.filter(name="add_class")
def add_class(field, css):
    """Add a CSS class to a form field widget when rendering in a template.
    Usage: {{ form.field|add_class:"form-control" }}
    """
    try:
        return field.as_widget(
            attrs={
                **(field.field.widget.attrs or {}),
                "class": f"{(field.field.widget.attrs.get('class', '') + ' ' + css).strip()}",
            }
        )
    except Exception:
        # Fallback to default rendering if anything unexpected occurs
        return field


@register.simple_tag
def render_field(field, **kwargs):
    """Render a Django form field with Bootstrap 5 markup, label, help, and errors.
    Usage: {% render_field form.my_field readonly=True %}
    """
    try:
        widget = field.field.widget
        base_classes = widget.attrs.get("class", "")

        # Merge kwargs into attrs, handling 'class' specially
        attrs = {**widget.attrs, **kwargs}
        if "class" in kwargs:
            attrs["class"] = f"{base_classes} {kwargs['class']}".strip()

        # Determine appropriate control class
        if isinstance(widget, widgets.CheckboxInput):
            # Single checkbox
            input_html = field.as_widget(
                attrs={
                    **attrs,
                    "class": f"form-check-input {attrs.get('class', base_classes)}".strip(),
                }
            )
            label_html = (
                field.label_tag(attrs={"class": "form-check-label"})
                if field.label
                else ""
            )
            content = format_html(
                '<div class="form-check">{}{}</div>', input_html, label_html
            )
        elif isinstance(widget, widgets.CheckboxSelectMultiple):
            # Group of checkboxes
            label_html = (
                field.label_tag(attrs={"class": "form-label"}) if field.label else ""
            )
            input_html = field.as_widget(attrs=attrs)
            content = format_html("{}{}", label_html, input_html)
        else:
            # Selects get form-select, others form-control
            if isinstance(widget, (widgets.Select, widgets.SelectMultiple)):
                ctrl_class = "form-select"
            else:
                ctrl_class = "form-control"

            final_class = f"{ctrl_class} {attrs.get('class', base_classes)}".strip()
            input_html = field.as_widget(attrs={**attrs, "class": final_class})
            label_html = (
                field.label_tag(attrs={"class": "form-label"}) if field.label else ""
            )
            content = format_html("{}{}", label_html, input_html)

        # Help text and errors
        help_html = (
            format_html('<div class="form-text">{}</div>', field.help_text)
            if field.help_text
            else ""
        )
        errors_html = ""
        if field.errors:
            errors_html = format_html_join(
                "",
                '<div class="invalid-feedback d-block">{0}</div>',
                ((e,) for e in field.errors),
            )
        return format_html(
            '<div class="mb-3">{}{}{}</div>',
            content,
            help_html,
            errors_html,
        )
    except Exception:
        # Fallback: default rendering
        return format_html('<div class="mb-3">{}</div>', field)


@register.filter
def media_scripts(media):
    """Return the list of JS paths from a Media object.
    Usage: {% for js in form.media|media_scripts %}
    """
    if hasattr(media, "_js"):
        paths = []
        for js in media._js:
            if hasattr(js, "_path"):
                paths.append(js._path)
            else:
                paths.append(str(js))
        return paths
    return []


@register.simple_tag
def requires_bg(student):
    """Return True/False whether the student requires a background check.
    Usage: {% requires_bg student as needs_bg %}
    """
    try:
        return bool(student.requires_background_check())
    except Exception:
        return False


@register.simple_tag
def needs_bg(student):
    """Return True/False whether the student requires a background check AND
    is missing at least one valid clearance.
    Usage: {% needs_bg student as missing_bg %}
    """
    try:
        return bool(student.needs_background_check())
    except Exception:
        return False


@register.filter
def background_check_status(person):
    """Return the status of active background clearance types for a student or adult.

    Each entry is a dict with ``check_type``, ``display`` (label),
    ``on_file`` (whether a valid cleared row exists), ``is_valid``,
    ``obtained_date``, ``expiration_date``, and ``required``.
    Types with no record on file are still listed so templates can display
    every required clearance.
    """
    from programs.models import Student
    from programs.models.adults import get_active_background_check_types

    if not person or not getattr(person, "pk", None):
        return []

    org = getattr(person, "organization", None)
    active_types = get_active_background_check_types(org)
    existing = {c.check_type_id: c for c in person.background_checks.all()}
    is_student = isinstance(person, Student)

    statuses = []
    for t in active_types:
        check = existing.get(t.id)
        is_req = (
            t.applies_to_student(person) if is_student else t.applies_to_adult(person)
        )
        statuses.append(
            {
                "check_type": t.name,
                "type_id": t.id,
                "display": t.name,
                "name": t.name,
                "on_file": check is not None and check.cleared,
                "is_valid": bool(check.is_valid) if check else False,
                "obtained_date": check.obtained_date if check else None,
                "expiration_date": check.expiration_date if check else None,
                "required": is_req,
            }
        )
    return statuses


@register.filter
def get_item(dictionary, key):
    """Get an item from a dictionary by key.
    Usage: {{ my_dict|get_item:my_key }}
    """
    if dictionary:
        return dictionary.get(key)
    return None


@register.filter
def get_relationship(adult, student):
    """Get the relationship type of an adult to a student via the
    AdultStudentRelationship through model.

    Usage: {{ adult|get_relationship:student }}

    Requires that the queryset has prefetched 'adultstudentrelationship_set'
    on the student (or adult) side to avoid N+1 queries.
    """
    from programs.models import AdultStudentRelationship

    if not adult or not student or not adult.pk or not student.pk:
        return ""
    # Try the through model directly
    try:
        return AdultStudentRelationship.objects.get(
            adult=adult, student=student
        ).relationship_to_student
    except AdultStudentRelationship.DoesNotExist:
        return ""


@register.filter
def multiply(value, arg):
    try:
        return float(value) * float(arg)
    except (ValueError, TypeError):
        return 0


@register.filter
def divide(value, arg):
    try:
        return float(value) / float(arg)
    except (ValueError, TypeError, ZeroDivisionError):
        return 0


@register.filter
def group_programs(programs):
    """Group a collection of programs by status into active, upcoming, and past lists.
    Usage: {% with grouped=programs|group_programs %}
    """
    from programs.utils.programs import group_programs_by_status

    if not programs:
        return {"active": [], "upcoming": [], "past": []}
    return group_programs_by_status(programs)
