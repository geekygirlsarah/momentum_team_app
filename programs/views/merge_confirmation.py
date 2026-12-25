"""Preview-and-confirm support shared by the tenant parent and student merges."""

from programs.utils.merges import MergeLoginConflict, MergeStale


class RecordMergePreviewMixin:
    """Render a side-by-side preview before a merge form is confirmed.

    Views call ``render_merge_preview`` when the form is valid but not yet
    confirmed, and ``handle_merge_refusal`` for guard errors raised by the
    merge service.
    """

    def merge_preview_details(self, record):
        """Extra rows describing ``record``; overridden per record type."""
        return []

    def render_merge_preview(self, form, keep, source):
        keep = type(keep)._base_manager.get(pk=keep.pk)
        source = type(source)._base_manager.get(pk=source.pk)
        preview = {
            "keep": keep,
            "source": source,
            "rows": [
                (label, keep_value, source_value)
                for (label, keep_value), (_, source_value) in zip(
                    self.merge_preview_details(keep),
                    self.merge_preview_details(source),
                )
            ],
            "login_moves": bool(source.user_id) and not keep.user_id,
            "names_differ": (
                (keep.display_name or "").casefold()
                != (source.display_name or "").casefold()
            ),
        }
        return self.render_to_response(
            self.get_context_data(form=form, merge_preview=preview)
        )

    def handle_merge_refusal(self, form, exc):
        """Return a response for a guard refusal, or ``None`` if not one."""
        if isinstance(exc, MergeStale):
            form.add_error(None, exc.messages[0])
            return self.render_merge_preview(
                form, form.cleaned_data["keep"], form.cleaned_data["source"]
            )
        if isinstance(exc, MergeLoginConflict):
            form.add_error(None, exc.messages[0])
            return self.form_invalid(form)
        return None
