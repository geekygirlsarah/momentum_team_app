"""Test helper for the preview-then-confirm tenant merge pages."""


def confirmed_merge(keep, source):
    """POST data that confirms merging ``source`` into ``keep`` as they are now."""

    def revision(record):
        return (
            type(record)
            ._base_manager.values_list("profile_revision", flat=True)
            .get(pk=record.pk)
        )

    return {
        "keep": keep.pk,
        "source": source.pk,
        "confirmed": "on",
        "keep_revision": revision(keep),
        "source_revision": revision(source),
    }
