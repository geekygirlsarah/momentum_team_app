from django import template

from organizations.utils import get_momentum_root_url

register = template.Library()


@register.simple_tag
def momentum_about_url():
    root_url = get_momentum_root_url()
    return f"{root_url}/about/" if root_url else ""
