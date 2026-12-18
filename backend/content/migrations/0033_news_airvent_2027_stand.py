"""Put AIRVent 2027 stand C8091 into the participation news."""

from __future__ import annotations

from django.db import migrations

_SLUG = "hoocon-airvent-2027"
_BODY = """
<p>Компания <strong>Hoocon</strong> (ООО «Хогон») планирует участие в
международной выставке <strong>AIRVent&nbsp;2027</strong> — отраслевом форуме
по вентиляции, кондиционированию и холодоснабжению жилых, коммерческих и
промышленных объектов.</p>
<p><strong>Когда и где.</strong> 1–4&nbsp;февраля 2027&nbsp;года, Москва,
МВЦ «Крокус Экспо», стенд&nbsp;C8091, павильон&nbsp;3, зал&nbsp;15.
Регистрация и программа — на сайте
<a href="https://airventmoscow.ru/ru/" rel="noopener noreferrer" target="_blank">AIRVent</a>.</p>
<p>Ближе к датам дополним программу встречи на стенде. Вопросы по продукции и
встрече на выставке — через <a href="/consultation">заявку на КП</a>,
по телефону 8 800 350-58-98 или
<a href="mailto:sales@hoocon.ru">sales@hoocon.ru</a>.</p>
<p><a href="/kontakty">Контакты Hoocon</a></p>
""".strip()


def _set_stand(apps, schema_editor) -> None:  # noqa: ANN001, ARG001
    """Replace the 'stand number later' paragraph with stand C8091."""
    News = apps.get_model("content", "News")
    news = News.objects.filter(slug=_SLUG).first()
    if news is None:
        return
    news.body = _BODY
    news.save(update_fields=["body", "updated_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("content", "0032_news_hva230_airvent_2027"),
    ]

    operations = [
        migrations.RunPython(_set_stand, migrations.RunPython.noop),
    ]
