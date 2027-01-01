"""Public URLs for the application wizard.

Mounted at ``/apply/`` from the project urlconf.
"""

from __future__ import annotations

from django.urls import path

from . import views

urlpatterns = [
    # --- Lead-mentor review pages (gated by applications.review_application) ---
    path(
        "review/",
        views.ApplicationReviewListView.as_view(),
        name="application_review_list",
    ),
    path(
        "review/cleanup-stale/",
        views.ApplicationCleanupView.as_view(),
        name="application_cleanup_stale",
    ),
    path(
        "review/messaging/",
        views.ApplicationEmailView.as_view(),
        name="application_review_messaging",
    ),
    path(
        "review/<str:application_id>/",
        views.ApplicationReviewDetailView.as_view(),
        name="application_review_detail",
    ),
    path(
        "review/<str:application_id>/documents/<int:submission_id>/download/",
        views.ApplicationReviewDocumentDownloadView.as_view(),
        name="application_review_document_download",
    ),
    path(
        "review/<str:application_id>/edit-typed-answers/",
        views.ApplicationTypedAnswerEditView.as_view(),
        name="application_review_edit_typed_answers",
    ),
    path(
        "review/<str:application_id>/edit-typed-profiles/",
        views.ApplicationTypedProfileDraftEditView.as_view(),
        name="application_review_edit_typed_profiles",
    ),
    path(
        "review/<str:application_id>/approve/",
        views.ApplicationApproveView.as_view(),
        name="application_review_approve",
    ),
    path(
        "review/<str:application_id>/identity-proposals/<int:proposal_id>/decision/",
        views.ApplicationIdentityProposalDecisionView.as_view(),
        name="application_review_identity_decision",
    ),
    path(
        "review/<str:application_id>/relationship-proposals/<int:proposal_id>/decision/",
        views.ApplicationRelationshipProposalDecisionView.as_view(),
        name="application_review_relationship_decision",
    ),
    path(
        "review/<str:application_id>/decline/",
        views.ApplicationDeclineView.as_view(),
        name="application_review_decline",
    ),
    path(
        "review/<str:application_id>/edit/",
        views.ApplicationEditView.as_view(),
        name="application_review_edit",
    ),
    path(
        "review/<str:application_id>/delete/",
        views.ApplicationDeleteView.as_view(),
        name="application_review_delete",
    ),
    path(
        "review/<str:application_id>/convert/",
        views.ApplicationConvertView.as_view(),
        name="application_review_convert",
    ),
    path(
        "review/<str:application_id>/resend-email/",
        views.ApplicationResendEmailView.as_view(),
        name="application_review_resend_email",
    ),
    path(
        "review/<str:application_id>/upload-document/",
        views.ApplicationStaffDocumentUploadView.as_view(),
        name="application_review_upload_document",
    ),
    # Step 1: welcome / start / resume
    path("", views.WelcomeView.as_view(), name="apply_start"),
    path("resume/", views.ResumeView.as_view(), name="apply_resume"),
    # Resume from a link in an email (no form, just lands on the wizard)
    path(
        "r/<str:application_id>/",
        views.ResumeLinkView.as_view(),
        name="apply_resume_link",
    ),
    path(
        "r/<str:application_id>/<str:token>/",
        views.ResumeLinkView.as_view(),
        name="apply_resume_link_with_token",
    ),
    # Wizard steps. Each step is keyed by application_id so the URL is
    # shareable / bookmarkable for the same in-progress application.
    path(
        "<str:application_id>/step2/",
        views.Step2ApplicantTypeView.as_view(),
        name="apply_step2",
    ),
    path(
        "<str:application_id>/step3/",
        views.Step3VerifyEmailView.as_view(),
        name="apply_step3",
    ),
    path(
        "<str:application_id>/verify-browser/",
        views.BrowserVerificationView.as_view(),
        name="apply_browser_verification",
    ),
    path(
        "<str:application_id>/step3/duplicate-found/",
        views.Step3DuplicateFoundView.as_view(),
        name="apply_duplicate_found",
    ),
    path(
        "<str:application_id>/step4/",
        views.Step4ProgramView.as_view(),
        name="apply_step4",
    ),
    path(
        "<str:application_id>/resend-code/",
        views.Step3ResendCodeView.as_view(),
        name="apply_step3_resend",
    ),
    # Continue alias — drops the user back into the wizard at their step.
    path(
        "<str:application_id>/continue/",
        views.ContinueView.as_view(),
        name="apply_continue",
    ),
    # Applicant withdraw: permanently delete their own pending application.
    path(
        "<str:application_id>/withdraw/",
        views.ApplicationWithdrawView.as_view(),
        name="apply_withdraw",
    ),
    path(
        "<str:application_id>/step5/",
        views.Step5StudentInfoView.as_view(),
        name="apply_step5",
    ),
    path(
        "<str:application_id>/step6/",
        views.Step6ExperienceView.as_view(),
        name="apply_step6",
    ),
    path(
        "<str:application_id>/step7/",
        views.Step7PrimaryParentView.as_view(),
        name="apply_step7",
    ),
    path(
        "<str:application_id>/step8/",
        views.Step8SecondaryParentView.as_view(),
        name="apply_step8",
    ),
    path(
        "<str:application_id>/swap-parents/",
        views.SwapParentsView.as_view(),
        name="apply_swap_parents",
    ),
    path(
        "<str:application_id>/step9/",
        views.Step9ConfirmView.as_view(),
        name="apply_step9",
    ),
    path(
        "<str:application_id>/submitted/",
        views.SubmittedView.as_view(),
        name="apply_submitted",
    ),
    # Step 10: post-approval signed-document download & re-upload page.
    # Only reachable once the application has been APPROVED by a lead
    # mentor; otherwise the view redirects to the applicant's current step.
    path(
        "<str:application_id>/documents/<int:document_id>/download/",
        views.Step10DocumentDownloadView.as_view(),
        name="apply_step10_document_download",
    ),
    path(
        "<str:application_id>/documents/access/",
        views.Step10DocumentAccessView.as_view(),
        name="apply_step10_document_access",
    ),
    path(
        "<str:application_id>/step10/",
        views.Step10DocumentsView.as_view(),
        name="apply_step10",
    ),
    # --- Mentor branch (applicant_type=MENTOR; skips Steps 3, 5-7, 9) ---
    path(
        "<str:application_id>/mentor/blocked/",
        views.MentorBlockedView.as_view(),
        name="apply_mentor_blocked",
    ),
    path(
        "<str:application_id>/mentor/info/",
        views.MentorInfoView.as_view(),
        name="apply_mentor_info",
    ),
    path(
        "<str:application_id>/mentor/clearances/interest/",
        views.MentorClearanceInterestView.as_view(),
        name="apply_mentor_clearance_interest",
    ),
    path(
        "<str:application_id>/mentor/clearances/detail/",
        views.MentorClearanceDetailView.as_view(),
        name="apply_mentor_clearance_detail",
    ),
    path(
        "<str:application_id>/mentor/confirm/",
        views.MentorConfirmView.as_view(),
        name="apply_mentor_confirm",
    ),
]
