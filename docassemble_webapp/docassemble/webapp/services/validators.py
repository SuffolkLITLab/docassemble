from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning
from wtforms import ValidationError
from docassemble.base.language.words import LazyWord as word

import warnings


def html_validator(form, field):  # pylint: disable=unused-argument
    """Field must not contain HTML"""
    if field.data is None:
        return
    warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)
    text = BeautifulSoup(field.data, "html.parser").get_text('')
    if text != field.data:
        raise ValidationError(word('Field cannot contain HTML'))
