from django.utils import timezone

from organizations.models import OrganizationManager, OrganizationQuerySet

from .action_items import ActionItem, ActionItemCompletion
from .adults import (
    CLEARANCE_VALIDITY_YEARS,
    Adult,
    AdultStudentRelationship,
    BackgroundCheck,
    BackgroundCheckType,
    _adult_photo_upload_to,
)
from .agreements import (
    MentorAgreement,
    MentorAgreementAcceptance,
    MentorAgreementSubmission,
    _agreement_submission_upload_to,
    _mentor_agreement_upload_to,
)
from .communication import (
    EmailDeliveryEvent,
    EmailDeliveryQuarantine,
    EmailHistory,
    EmailHistoryAddress,
    EmailHistoryBatch,
    TrustedOutgoingEmailRecipient,
)
from .email_claims import ProfileEmailClaim
from .enrollments import Enrollment
from .fields import (
    EncryptedCharField,
    EncryptedFieldFile,
    EncryptedFileDescriptor,
    EncryptedFileField,
    EncryptedTextField,
    _get_legacy_fernet,
    get_fernet,
    sync_linked_user,
)
from .finances import (
    Fee,
    FeeAssignment,
    Payment,
    SlidingScale,
    SlidingScaleSettings,
    TaxForm,
    _tax_form_upload_to,
)
from .geocoding import AddressGeocode
from .groups import Group, Team
from .mentor_onboarding import (
    MentorOnboardingApprovalConfirmation,
    MentorOnboardingStep,
    MentorOnboardingStepCompletion,
)
from .notifications import Notification, UserNotificationStatus
from .permissions import RolePermission
from .programs import (
    Program,
    ProgramDocument,
    ProgramFeature,
    ProgramQuerySet,
    _program_document_upload_to,
)
from .schools import RaceEthnicity, School, SchoolDistrict
from .student_photo_retention import StudentPhotoRetentionInventory
from .students import (
    Student,
    StudentDocument,
    _student_document_upload_to,
    _student_photo_upload_to,
)
from .support import SupportMessage, SupportTicket

__all__ = [
    "ActionItem",
    "ActionItemCompletion",
    "AddressGeocode",
    "Adult",
    "AdultStudentRelationship",
    "BackgroundCheck",
    "BackgroundCheckType",
    "CLEARANCE_VALIDITY_YEARS",
    "EmailDeliveryEvent",
    "EmailDeliveryQuarantine",
    "EmailHistory",
    "EmailHistoryAddress",
    "EmailHistoryBatch",
    "TrustedOutgoingEmailRecipient",
    "EncryptedCharField",
    "EncryptedFieldFile",
    "EncryptedFileDescriptor",
    "EncryptedFileField",
    "EncryptedTextField",
    "Enrollment",
    "Fee",
    "FeeAssignment",
    "Group",
    "MentorAgreement",
    "MentorAgreementAcceptance",
    "MentorAgreementSubmission",
    "MentorOnboardingApprovalConfirmation",
    "MentorOnboardingStep",
    "MentorOnboardingStepCompletion",
    "Notification",
    "OrganizationManager",
    "OrganizationQuerySet",
    "Payment",
    "ProfileEmailClaim",
    "Program",
    "ProgramDocument",
    "ProgramFeature",
    "ProgramQuerySet",
    "RaceEthnicity",
    "RolePermission",
    "School",
    "SchoolDistrict",
    "SlidingScale",
    "SlidingScaleSettings",
    "Student",
    "StudentDocument",
    "StudentPhotoRetentionInventory",
    "SupportMessage",
    "SupportTicket",
    "TaxForm",
    "Team",
    "UserNotificationStatus",
    "_agreement_submission_upload_to",
    "_adult_photo_upload_to",
    "_get_legacy_fernet",
    "_mentor_agreement_upload_to",
    "_program_document_upload_to",
    "_student_document_upload_to",
    "_student_photo_upload_to",
    "_tax_form_upload_to",
    "get_fernet",
    "sync_linked_user",
    "timezone",
]
