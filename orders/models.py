from decimal import Decimal
from urllib.parse import quote, urlsplit

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models

from organizations.models import OrganizationManager, OrganizationQuerySet


class Vendor(models.Model):
    """A reference-list vendor the team orders from.

    Vendors are org-wide (not tied to a single program) so every program's
    order form shares the same dropdown. Mentors/Lead Mentors pick a vendor
    when grouping requested items into an ``Order``, or choose "Not listed"
    and type their own; see ``Order.vendor_name`` for the snapshot design.
    """

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="vendors",
        help_text="Organization that owns this vendor (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    name = models.CharField(max_length=255, verbose_name="Name")
    website = models.URLField(max_length=500, blank=True, verbose_name="Website")
    contact_email = models.EmailField(blank=True, verbose_name="Contact email")
    contact_phone = models.CharField(
        max_length=50, blank=True, verbose_name="Contact phone"
    )
    notes = models.TextField(blank=True, verbose_name="Notes")

    class Meta:
        verbose_name = "Vendor"
        verbose_name_plural = "Vendors"
        ordering = ["name"]
        unique_together = ("organization", "name")

    def __str__(self):
        return self.name


class ShippingCarrier(models.Model):
    """An org-wide shipping company carriers the team tracks packages with.

    Carriers are a Lead-Mentor-managed reference list (like ``Vendor``). Each
    carries a ``tracking_url_template`` containing a ``{number}`` placeholder,
    so the tracking number on an order can link straight to the shipment's
    page (e.g. UPS: ``https://www.ups.com/track?track=yes&trackNums={number}``).
    """

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="shipping_carriers",
        help_text="Organization that owns this shipping carrier (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    name = models.CharField(max_length=255, verbose_name="Name")
    tracking_url_template = models.CharField(
        max_length=500,
        blank=True,
        verbose_name="Tracking URL template",
        help_text=(
            "URL to look up a package, with {number} where the tracking number "
            "goes. e.g. https://www.ups.com/track?track=yes&trackNums={number}."
        ),
    )

    class Meta:
        verbose_name = "Shipping company"
        verbose_name_plural = "Shipping companies"
        ordering = ["name"]
        unique_together = ("organization", "name")

    def __str__(self):
        return self.name

    def format_tracking_url(self, tracking_number):
        """The tracking URL for ``tracking_number``, or ``None`` when no
        template is configured."""
        if not self.tracking_url_template:
            return None
        url = self.tracking_url_template.replace(
            "{number}", quote(tracking_number or "", safe="")
        )
        parsed_url = urlsplit(url)
        if parsed_url.scheme.lower() not in {"http", "https"} or not parsed_url.netloc:
            return ""
        return url


class Order(models.Model):
    """A grouped purchase order: a list of ``OrderItem`` requests placed
    together with a single vendor.

    Students and mentors place individual ``OrderItem`` requests, which sit in
    the unassigned pool until a mentor/Lead Mentor groups them into an
    ``Order``. The order carries the vendor (from the reference list or a
    free-text "Not listed" entry), the overall pending/ordered status, and the
    posted tax/shipping costs so ``total`` reflects the authentic amount.
    """

    STATUS_PENDING = "pending"
    STATUS_ORDERED = "ordered"
    STATUS_SHIPPED = "shipped"
    STATUS_RECEIVED = "received"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Ready to place order"),
        (STATUS_ORDERED, "Ordered"),
        (STATUS_SHIPPED, "Shipped"),
        (STATUS_RECEIVED, "Received"),
    ]

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="orders",
        help_text="Organization that owns this order (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    program = models.ForeignKey(
        "programs.Program",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders",
        verbose_name="Program",
        help_text="Program this order is being placed for.",
    )
    vendor = models.ForeignKey(
        Vendor,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders",
        verbose_name="Vendor",
        help_text="The reference-list vendor this order is placed with (optional).",
    )
    vendor_name = models.CharField(
        max_length=255,
        blank=True,
        verbose_name="Vendor name",
        help_text=(
            "Snapshot of the vendor name (from the reference list, or the "
            "'Not listed' name a mentor typed). Kept so order text survives "
            "a vendor being renamed or deleted."
        ),
    )
    vendor_url = models.URLField(
        max_length=500,
        blank=True,
        verbose_name="Vendor website",
        help_text="Snapshot of the vendor website (reference list or custom).",
    )
    notes = models.TextField(blank=True, verbose_name="Notes")
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders_created",
        verbose_name="Created by",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    ordered_at = models.DateTimeField(null=True, blank=True, verbose_name="Ordered on")
    ordered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders_marked_ordered",
        verbose_name="Marked ordered by",
    )
    shipping_carrier = models.ForeignKey(
        ShippingCarrier,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders",
        verbose_name="Shipping company",
        help_text="Carrier used to ship this order (from the shipping companies list).",
    )
    shipping_cost = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="Shipping cost",
        help_text="Amount charged for shipping, added to the order total.",
    )
    tax = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="Tax",
        help_text="Sales tax charged, added to the order total.",
    )
    tracking_number = models.CharField(
        max_length=200,
        blank=True,
        verbose_name="Tracking number",
    )
    shipped_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="Shipped on",
        help_text="Date the order left the vendor.",
    )
    delivery_estimate = models.DateField(
        null=True,
        blank=True,
        verbose_name="Estimated delivery",
        help_text="Expected delivery date from the carrier.",
    )

    class Meta:
        verbose_name = "Order"
        verbose_name_plural = "Orders"
        ordering = ["-created_at"]

    def __str__(self):
        vendor = self.vendor_name or "no vendor"
        return f"Order #{self.pk} ({vendor})"

    @property
    def item_count(self):
        items = self.organization_items
        return len(items) if isinstance(items, list) else items.count()

    @property
    def organization_items(self):
        """Items owned by the same organization as this order."""
        prefetched_items = getattr(self, "_prefetched_objects_cache", {}).get("items")
        if prefetched_items is not None:
            return [
                item
                for item in prefetched_items
                if item.organization_id == self.organization_id
            ]
        return self.items.filter(organization_id=self.organization_id)

    @property
    def total(self):
        """Authentic total: priced items plus posted tax and shipping costs.

        Returns ``None`` when nothing has a price and no tax/shipping costs
        are posted (so "estimated total" can stay blank on pending orders).
        Coerces strings so the property is safe on freshly constructed
        instances too."""
        totals = [
            item.total for item in self.organization_items if item.total is not None
        ]
        extras = Decimal("0")
        if self.shipping_cost:
            extras += Decimal(str(self.shipping_cost))
        if self.tax:
            extras += Decimal(str(self.tax))
        if not totals and not extras:
            return None
        return sum(totals, Decimal("0")) + extras

    @property
    def tracking_url(self):
        """Tracking URL derived from the carrier's template, or ``None`` when
        there's no template or no tracking number."""
        carrier = self.organization_shipping_carrier
        if not self.tracking_number or carrier is None:
            return None
        return carrier.format_tracking_url(self.tracking_number)

    @property
    def organization_shipping_carrier(self):
        """Carrier only when it belongs to the same organization as this order."""
        if not self.shipping_carrier_id:
            return None
        carrier = self.shipping_carrier
        if carrier.organization_id != self.organization_id:
            return None
        return carrier


class OrderItem(models.Model):
    """A single requested item, placed by a student or mentor.

    Items start in the unassigned "pool" (``order`` is null). A mentor/Lead
    Mentor groups them into an ``Order``, after which the item's creator can
    no longer edit it. ``program`` records where the request came from so the
    pool stays grouped by program on the requests page.
    """

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="items",
        verbose_name="Order",
        help_text=(
            "The order this item was grouped into. Items with no order are "
            "still awaiting grouping."
        ),
    )
    program = models.ForeignKey(
        "programs.Program",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_items",
        verbose_name="Program",
        help_text="Program this item was requested from.",
    )
    item_name = models.CharField(max_length=255, verbose_name="Item")
    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("1"),
        validators=[MinValueValidator(Decimal("0.01"))],
        verbose_name="Quantity",
        help_text="How many you need. Decimal quantities (e.g. 2.5 ft of extrusion) are fine.",
    )
    unit_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="Unit price",
        help_text="Estimated price per item — helpful for budgeting. Leave blank if unknown.",
    )
    url = models.URLField(
        max_length=500,
        blank=True,
        verbose_name="Link to item",
        help_text="A URL to the part, tool, or product page.",
    )
    vendor = models.ForeignKey(
        Vendor,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_items",
        verbose_name="Vendor",
        help_text="The reference-list vendor this item is requested from (optional).",
    )
    vendor_name = models.CharField(
        max_length=255,
        blank=True,
        verbose_name="Vendor name",
        help_text=(
            "Snapshot of the requested vendor's name (from the reference list, "
            "or the 'Not listed' name a requester typed). Kept so the request's "
            "text survives a vendor being renamed or deleted."
        ),
    )
    vendor_url = models.URLField(
        max_length=500,
        blank=True,
        verbose_name="Vendor website",
        help_text="Snapshot of the requested vendor's website (reference list or custom).",
    )
    team = models.ForeignKey(
        "programs.Team",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_items",
        verbose_name="Team",
        help_text="Optional team this item is requested for.",
    )
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="order_items",
        help_text="Organization that owns this order item (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    groups = models.ManyToManyField(
        "programs.Group",
        blank=True,
        related_name="order_items",
        verbose_name="Groups",
        help_text="Optional program groups this item is for.",
    )
    notes = models.TextField(blank=True, verbose_name="Notes")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_items_requested",
        verbose_name="Requested by",
    )
    requested_at = models.DateTimeField(auto_now_add=True, verbose_name="Requested on")

    class Meta:
        verbose_name = "Order item"
        verbose_name_plural = "Order items"
        ordering = ["-requested_at"]

    def __str__(self):
        return f"{self.item_name} x{self.quantity_normalized}"

    @property
    def quantity_normalized(self):
        """Quantity without trailing zeros (e.g. ``2.5`` not ``2.50``)."""
        return Decimal(str(self.quantity)).normalize()

    @property
    def total(self):
        """Estimated total (``quantity * unit_price``) or ``None`` when no
        price was given. Coerces strings so the property is safe on freshly
        constructed instances too."""
        if self.unit_price is None:
            return None
        qty = Decimal(str(self.quantity)) if self.quantity is not None else Decimal("0")
        return qty * Decimal(str(self.unit_price))

    @property
    def requested_by_name(self):
        """Display name of the person who requested this item."""
        return user_display_name(self.requested_by)

    @property
    def vendor_name_display(self):
        """Requested vendor name: the snapshot if set, else the reference-list
        vendor's name (covers items created directly, bypassing the form's
        snapshot write)."""
        if self.vendor_name:
            return self.vendor_name
        if self.vendor_id:
            return self.vendor.name
        return ""

    @property
    def status_key(self):
        """Machine-readable status derived from the item's order membership:
        ``"pending"`` (unassigned pool), ``"ready"`` (in an order ready to be
        placed), ``"ordered"``, ``"shipped"`` or ``"received"`` (from the
        parent order)."""
        if self.order_id is None:
            return "pending"
        if self.order.status == Order.STATUS_PENDING:
            return "ready"
        if self.order.status == Order.STATUS_SHIPPED:
            return "shipped"
        if self.order.status == Order.STATUS_RECEIVED:
            return "received"
        return "ordered"

    def get_status_display(self):
        """Human label for :attr:`status_key` (no real ``status`` field exists,
        so this name doesn't collide with Django's field-based method)."""
        return {
            "pending": "Pending",
            "ready": "Ready to order",
            "ordered": "Ordered",
            "shipped": "Shipped",
            "received": "Received",
        }[self.status_key]


def user_display_name(user):
    """Best display name for a user who requested items or created an order."""
    if user is None:
        return "Deleted user"
    from programs.models import Adult, Student

    try:
        return user.student_profile.display_name
    except Student.DoesNotExist:
        pass
    try:
        return user.adult_profile.display_name
    except Adult.DoesNotExist:
        pass
    return user.get_full_name() or user.username
