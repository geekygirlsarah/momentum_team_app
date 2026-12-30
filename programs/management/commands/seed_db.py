from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.text import slugify

from badges.models import Badge, StudentBadge
from orders.models import Order, OrderItem, ShippingCarrier, Vendor
from organizations.models import Organization
from programs.models import (
    Adult,
    AdultStudentRelationship,
    BackgroundCheck,
    BackgroundCheckType,
    Enrollment,
    Fee,
    Payment,
    Program,
    ProgramFeature,
    School,
    SchoolDistrict,
    SlidingScale,
    Student,
    Team,
)


class Command(BaseCommand):
    help = "Seeds the database with test data for development"

    def add_arguments(self, parser):
        parser.add_argument(
            "--organization",
            required=True,
            help="Subdomain of the existing organization to seed.",
        )

    def handle(self, *args, **options):
        try:
            self.organization = Organization.objects.get(
                subdomain=options["organization"]
            )
        except Organization.DoesNotExist:
            raise CommandError("Organization not found.") from None

        self.stdout.write("Seeding database...")

        today = date.today()
        this_year = today.year

        schools = self._seed_schools()
        features = self._seed_features()
        programs = self._seed_programs(this_year, features, today)
        adults = self._seed_adults(this_year)
        students = self._seed_students(this_year, schools, adults)

        enrollments = self._seed_enrollments(programs, students, today)
        self._seed_fees(programs, today)
        self._seed_sliding_scales(programs, students, today)
        self._seed_payments(enrollments, programs, today)
        self._seed_badges(students, programs)
        self._seed_vendors()
        self._seed_shipping_carriers()
        self._seed_attendance(programs, students, today)
        self._seed_outreach(programs, students, adults, today)
        self._seed_travel(programs, students, adults, today)
        _seed_orders(programs, self.organization)
        _seed_calendars(programs, today, self.organization)

        self.stdout.write(self.style.SUCCESS("Successfully seeded database"))

    def _email_for(self, role, first_name, last_name, index):
        first = slugify(first_name)[:8]
        last = slugify(last_name)[:8]
        return (
            f"swithee+seed-{self.organization.pk}-{role}-{first}-{last}-{index}"
            "@andrew.cmu.edu"
        )

    def _seed_schools(self):
        school_data = [
            {"name": "Pittsburgh Science Magnet", "district": "PPS"},
            {"name": "Steel Valley High", "district": "Steel Valley"},
            {"name": "Riverview STEM Academy", "district": "Riverview"},
            {"name": "Three Rivers Charter", "district": "Charter"},
        ]
        schools = []
        for school in school_data:
            district_name = school.pop("district")
            district, _ = SchoolDistrict.objects.get_or_create(
                organization=self.organization, name=district_name
            )
            school_obj, _ = School.objects.update_or_create(
                organization=self.organization,
                name=school["name"],
                defaults={"district": district},
            )
            schools.append(school_obj)
        return schools

    def _seed_features(self):
        feature_data = [
            {
                "key": "discord",
                "name": "Discord",
                "description": "Enable Discord handle collection.",
                "display_order": 10,
            },
            {
                "key": "background-checks",
                "name": "Background Checks",
                "description": "Enable background clearance fields.",
                "display_order": 20,
            },
            {
                "key": "cmu-andrew",
                "name": "CMU Andrew ID",
                "description": "Enable Andrew ID fields.",
                "display_order": 30,
            },
            {
                "key": "tshirt-size",
                "name": "T-shirt Sizes",
                "description": "Enable T-shirt size field collection.",
                "display_order": 40,
            },
            {
                "key": "orders",
                "name": "Order Requests",
                "description": (
                    "Enable students to request parts/tools/supplies through the "
                    "order request system. Mentors can always access it."
                ),
                "display_order": 70,
            },
            {
                "key": "badges",
                "name": "Badges",
                "description": "Enable student badges for this program.",
                "display_order": 60,
            },
            {
                "key": "travel",
                "name": "Travel",
                "description": (
                    "Enable the Travel section: trip info, student signups with "
                    "parent approval, mentor signups, and cost check-lists."
                ),
                "display_order": 90,
            },
        ]

        features_by_key = {}
        for feature in feature_data:
            feature_obj, _ = ProgramFeature.objects.update_or_create(
                organization=self.organization,
                key=feature["key"],
                defaults=feature,
            )
            features_by_key[feature_obj.key] = feature_obj
        return features_by_key

    def _seed_programs(self, this_year, features, today):
        # The four `this_year` programs below are anchored to `today` with fixed
        # day offsets so they are always "current", no matter which day the seed
        # runs. The this_year-2/-1 programs are always in the past and the
        # this_year+1 programs always in the future, so their calendar-year dates
        # need no rebasing. This keeps the dev dataset's past/current/future
        # spread (and the seed test's variety assertions) stable year-round.
        program_blueprints = [
            {
                "name": f"Astro Robotics {this_year - 2}",
                "description": "Archived aerospace robotics workshop season.",
                "active": False,
                "start_date": date(this_year - 2, 1, 15),
                "end_date": date(this_year - 2, 5, 31),
                "cost": "$325",
                "grade_range_start": 7,
                "grade_range_end": 12,
                "feature_keys": ["discord", "background-checks"],
            },
            {
                "name": f"Bioengineering Builders {this_year - 2}",
                "description": "Archived biomedical design challenge.",
                "active": False,
                "start_date": date(this_year - 2, 8, 20),
                "end_date": date(this_year - 2, 12, 10),
                "cost": "$280",
                "grade_range_start": 6,
                "grade_range_end": 11,
                "feature_keys": ["discord"],
            },
            {
                "name": f"Quantum Makers {this_year - 1}",
                "description": "Archived hands-on quantum concepts program.",
                "active": False,
                "start_date": date(this_year - 1, 2, 1),
                "end_date": date(this_year - 1, 6, 15),
                "cost": "$350",
                "grade_range_start": 8,
                "grade_range_end": 12,
                "feature_keys": ["discord", "cmu-andrew"],
            },
            {
                "name": f"Clean Energy Cadets {this_year - 1}",
                "description": "Archived climate-tech build and outreach program.",
                "active": False,
                "start_date": date(this_year - 1, 9, 1),
                "end_date": date(this_year - 1, 12, 20),
                "cost": "$260",
                "grade_range_start": 5,
                "grade_range_end": 10,
                "feature_keys": ["discord", "tshirt-size"],
            },
            {
                "name": f"Girls of Steel FRC {this_year}",
                "description": "Current flagship FIRST Robotics Competition team season.",
                "active": True,
                "start_date": today - timedelta(days=90),
                "end_date": today + timedelta(days=60),
                "cost": "$500",
                "grade_range_start": 9,
                "grade_range_end": 12,
                "feature_keys": [
                    "discord",
                    "background-checks",
                    "cmu-andrew",
                    "tshirt-size",
                    "badges",
                    "orders",
                    "travel",
                ],
            },
            {
                "name": f"AI + Vision Robotics {this_year}",
                "description": "Current computer vision and autonomous controls cohort.",
                "active": True,
                "start_date": today - timedelta(days=60),
                "end_date": today + timedelta(days=120),
                "cost": "$420",
                "grade_range_start": 8,
                "grade_range_end": 12,
                "feature_keys": ["discord", "cmu-andrew"],
            },
            {
                "name": f"Mechanical Design Lab {this_year}",
                "description": "Current CAD and fabrication intensive.",
                "active": True,
                "start_date": today - timedelta(days=30),
                "end_date": today + timedelta(days=150),
                "cost": "$360",
                "grade_range_start": 7,
                "grade_range_end": 12,
                "feature_keys": ["discord", "tshirt-size"],
            },
            {
                "name": f"STEM Outreach Ambassadors {this_year}",
                "description": "Current community outreach and mentoring program.",
                "active": True,
                "start_date": today - timedelta(days=120),
                "end_date": today + timedelta(days=30),
                "cost": "$200",
                "grade_range_start": 6,
                "grade_range_end": 12,
                "feature_keys": ["discord"],
            },
            {
                "name": f"Aerospace Systems {this_year + 1}",
                "description": "Upcoming launch systems and controls program.",
                "active": True,
                "start_date": date(this_year + 1, 1, 10),
                "end_date": date(this_year + 1, 5, 20),
                "cost": "$390",
                "grade_range_start": 8,
                "grade_range_end": 12,
                "feature_keys": ["discord", "background-checks"],
            },
            {
                "name": f"Biomedical Robotics {this_year + 1}",
                "description": "Upcoming assistive robotics design cohort.",
                "active": True,
                "start_date": date(this_year + 1, 3, 1),
                "end_date": date(this_year + 1, 8, 1),
                "cost": "$410",
                "grade_range_start": 7,
                "grade_range_end": 12,
                "feature_keys": ["discord", "cmu-andrew"],
            },
            {
                "name": f"Data Science for Robotics {this_year + 1}",
                "description": "Upcoming analytics and telemetry program.",
                "active": True,
                "start_date": date(this_year + 1, 6, 1),
                "end_date": date(this_year + 1, 11, 20),
                "cost": "$340",
                "grade_range_start": 6,
                "grade_range_end": 11,
                "feature_keys": ["discord", "tshirt-size"],
            },
            {
                "name": f"Climate Tech Innovators {this_year + 1}",
                "description": "Upcoming sustainability-focused engineering cohort.",
                "active": True,
                "start_date": date(this_year + 1, 9, 1),
                "end_date": date(this_year + 1, 12, 15),
                "cost": "$275",
                "grade_range_start": 5,
                "grade_range_end": 10,
                "feature_keys": ["discord"],
            },
        ]

        programs = []
        for blueprint in program_blueprints:
            program_fields = {
                "description": blueprint["description"],
                "active": blueprint["active"],
                "start_date": blueprint["start_date"],
                "end_date": blueprint["end_date"],
                "cost": blueprint["cost"],
                "grade_range_start": blueprint["grade_range_start"],
                "grade_range_end": blueprint["grade_range_end"],
            }
            program_obj, _ = Program.objects.update_or_create(
                organization=self.organization,
                name=blueprint["name"],
                defaults=program_fields,
            )
            program_obj.features.set(
                [features[key] for key in blueprint["feature_keys"] if key in features]
            )
            programs.append(program_obj)

        return programs

    def _seed_adults(self, this_year):
        parent_data = [
            ("Morgan", "Sample"),
            ("Riley", "Sample"),
            ("Avery", "Example"),
            ("Taylor", "Example"),
            ("Casey", "Demo"),
            ("Jordan", "Demo"),
            ("Quinn", "Test"),
            ("Reese", "Test"),
            ("Skyler", "Fiction"),
            ("Parker", "Fiction"),
            ("Rowan", "Mock"),
            ("Jamie", "Mock"),
        ]

        parents = []
        for idx, (first_name, last_name) in enumerate(parent_data, start=1):
            email = self._email_for("parent", first_name, last_name, idx)
            parent, _ = Adult.objects.update_or_create(
                organization=self.organization,
                personal_email=email,
                defaults={
                    "organization": self.organization,
                    "legal_first_name": first_name,
                    "last_name": last_name,
                    "is_parent": True,
                    "is_mentor": False,
                    "is_alumni": False,
                    "can_receive_texts": idx % 2 == 0,
                    "email_updates": idx % 3 != 0,
                    "phone_number": f"412555{1000 + idx}",
                },
            )
            parents.append(parent)

        mentor_data = [
            {
                "legal_first_name": "Sage",
                "last_name": "Mentor",
                "paca": True,
                "patch": True,
                "fbi": True,
                "expires": date(this_year + 1, 12, 31),
            },
            {
                "legal_first_name": "Alex",
                "last_name": "Coach",
                "paca": True,
                "patch": True,
                "fbi": False,
                "expires": date(this_year + 1, 12, 31),
            },
            {
                "legal_first_name": "Jordan",
                "last_name": "Guide",
                "paca": True,
                "patch": False,
                "fbi": False,
                "expires": date(this_year + 1, 12, 31),
            },
            {
                "legal_first_name": "Casey",
                "last_name": "Helper",
                "paca": True,
                "patch": True,
                "fbi": True,
                "expires": date(this_year, 11, 1),
            },
        ]

        mentors = []
        for idx, mentor_info in enumerate(mentor_data, start=1):
            mentor, _ = Adult.objects.update_or_create(
                organization=self.organization,
                personal_email=self._email_for(
                    "mentor",
                    mentor_info["legal_first_name"],
                    mentor_info["last_name"],
                    idx,
                ),
                defaults={
                    "organization": self.organization,
                    "legal_first_name": mentor_info["legal_first_name"],
                    "last_name": mentor_info["last_name"],
                    "is_parent": False,
                    "is_mentor": True,
                    "is_alumni": False,
                    "start_year": this_year - 3,
                    "email_updates": True,
                },
            )
            _seed_clearances(
                mentor,
                paca=mentor_info["paca"],
                patch=mentor_info["patch"],
                fbi=mentor_info["fbi"],
                expires=mentor_info["expires"],
                organization=self.organization,
            )
            mentors.append(mentor)

        alumni_data = [
            {
                "legal_first_name": "Finley",
                "last_name": "Graduate",
                "college": "Carnegie Mellon University",
                "field_of_study": "Electrical Engineering",
            },
            {
                "legal_first_name": "Kai",
                "last_name": "Alumni",
                "college": "University of Pittsburgh",
                "field_of_study": "Computer Science",
            },
        ]

        alumni = []
        for idx, alumnus in enumerate(alumni_data, start=1):
            alum, _ = Adult.objects.update_or_create(
                organization=self.organization,
                personal_email=self._email_for(
                    "alumni",
                    alumnus["legal_first_name"],
                    alumnus["last_name"],
                    idx,
                ),
                defaults={
                    "organization": self.organization,
                    "legal_first_name": alumnus["legal_first_name"],
                    "last_name": alumnus["last_name"],
                    "is_parent": False,
                    "is_mentor": False,
                    "is_alumni": True,
                    "login_enabled": True,
                    "college": alumnus["college"],
                    "field_of_study": alumnus["field_of_study"],
                    "ok_to_contact": True,
                },
            )
            alumni.append(alum)

        return {
            "parents": parents,
            "mentors": mentors,
            "alumni": alumni,
        }

    def _seed_students(self, this_year, schools, adults):
        students = []
        first_names = [
            "Ava",
            "Mia",
            "Zoe",
            "Lila",
            "Nora",
            "Ruby",
            "Ivy",
            "Eden",
            "Luna",
            "Aria",
            "Skye",
            "Cora",
        ]

        # Re-use and rotate family last names to create obvious sibling groups.
        family_last_names = [
            "Sample",
            "Example",
            "Demo",
            "Test",
            "Fiction",
            "Mock",
        ]

        parent_pool = adults["parents"]
        for idx, first_name in enumerate(first_names):
            family_index = idx // 2
            last_name = family_last_names[family_index]
            primary_contact = parent_pool[(family_index * 2) % len(parent_pool)]
            secondary_contact = parent_pool[(family_index * 2 + 1) % len(parent_pool)]
            graduation_year = this_year + (idx % 6) + 1

            student, _ = Student.objects.update_or_create(
                organization=self.organization,
                personal_email=self._email_for(
                    "student", first_name, last_name, idx + 1
                ),
                defaults={
                    "organization": self.organization,
                    "legal_first_name": first_name,
                    "preferred_first_name": first_name,
                    "last_name": last_name,
                    "school": schools[idx % len(schools)],
                    "graduation_year": graduation_year,
                    "on_discord": idx % 2 == 0,
                    "discord_handle": f"{first_name.lower()}.{last_name.lower()}",
                },
            )

            # Primary/secondary are relationship-row pointers now; the setter
            # keeps the through row and pointer in sync.
            student.primary_contact = primary_contact
            student.secondary_contact = secondary_contact
            student.save(
                update_fields=[
                    "primary_contact_relationship",
                    "secondary_contact_relationship",
                ]
            )

            AdultStudentRelationship.objects.get_or_create(
                organization=self.organization,
                adult=primary_contact,
                student=student,
                defaults={"relationship_to_student": "parent"},
            )
            AdultStudentRelationship.objects.get_or_create(
                organization=self.organization,
                adult=secondary_contact,
                student=student,
                defaults={"relationship_to_student": "parent"},
            )
            students.append(student)

        return students

    def _seed_enrollments(self, programs, students, today):
        past_programs = [p for p in programs if p.end_date and p.end_date < today]
        current_programs = [
            p
            for p in programs
            if p.start_date and p.end_date and p.start_date <= today <= p.end_date
        ]
        future_programs = [p for p in programs if p.start_date and p.start_date > today]

        enrollments = []
        for idx, student in enumerate(students):
            picks = [
                past_programs[idx % len(past_programs)],
                current_programs[idx % len(current_programs)],
                current_programs[(idx + 1) % len(current_programs)],
                future_programs[idx % len(future_programs)],
            ]
            for program in picks:
                enrollment, _ = Enrollment.objects.get_or_create(
                    organization=self.organization,
                    student=student,
                    program=program,
                    defaults={
                        "active": program.start_date <= today <= program.end_date
                    },
                )
                enrollments.append(enrollment)

        return enrollments

    def _seed_fees(self, programs, today):
        for program in programs:
            registration_amount = Decimal("175.00")
            materials_amount = Decimal("225.00")
            if program.start_date and program.start_date > today:
                registration_amount = Decimal("200.00")
                materials_amount = Decimal("240.00")

            Fee.objects.update_or_create(
                organization=self.organization,
                program=program,
                name="Registration",
                defaults={
                    "amount": registration_amount,
                    "effective_date": program.start_date,
                    "due_date": program.start_date,
                },
            )
            Fee.objects.update_or_create(
                organization=self.organization,
                program=program,
                name="Materials",
                defaults={
                    "amount": materials_amount,
                    "effective_date": program.start_date,
                    "due_date": program.start_date,
                },
            )

    def _seed_sliding_scales(self, programs, students, today):
        current_programs = [
            p
            for p in programs
            if p.start_date and p.end_date and p.start_date <= today <= p.end_date
        ]
        if not current_programs:
            return

        primary_program = current_programs[0]
        discount_values = [
            Decimal("10.00"),
            Decimal("15.00"),
            Decimal("20.00"),
            Decimal("25.00"),
            Decimal("35.00"),
            Decimal("50.00"),
        ]
        for idx, discount in enumerate(discount_values):
            is_pending = idx % 4 == 0
            SlidingScale.objects.update_or_create(
                organization=self.organization,
                student=students[idx],
                defaults={
                    "percent": discount,
                    "date": primary_program.start_date,
                    "family_size": 3 + idx,
                    "adjusted_gross_income": Decimal("30000.00") + Decimal(idx * 4500),
                    "status": (
                        SlidingScale.STATUS_PENDING
                        if is_pending
                        else SlidingScale.STATUS_APPROVED
                    ),
                    "notes": "Seeded income-based discount",
                },
            )

    def _seed_payments(self, enrollments, programs, today):
        current_program_ids = {
            p.id
            for p in programs
            if p.start_date and p.end_date and p.start_date <= today <= p.end_date
        }
        future_program_ids = {
            p.id for p in programs if p.start_date and p.start_date > today
        }

        for idx, enrollment in enumerate(enrollments):
            if (
                enrollment.program_id not in current_program_ids
                and enrollment.program_id not in future_program_ids
            ):
                continue

            status_selector = idx % 3
            registration_amount = (
                Decimal("175.00")
                if enrollment.program_id in current_program_ids
                else Decimal("200.00")
            )
            materials_amount = (
                Decimal("225.00")
                if enrollment.program_id in current_program_ids
                else Decimal("240.00")
            )
            paid_on = enrollment.program.start_date or today

            if status_selector == 0:
                Payment.objects.update_or_create(
                    organization=self.organization,
                    student=enrollment.student,
                    program=enrollment.program,
                    paid_on=paid_on,
                    amount=registration_amount,
                    paid_via="check",
                    defaults={
                        "check_number": 5000 + idx,
                        "notes": "Seed: first installment paid",
                    },
                )
                Payment.objects.update_or_create(
                    organization=self.organization,
                    student=enrollment.student,
                    program=enrollment.program,
                    paid_on=paid_on,
                    amount=materials_amount,
                    paid_via="credit_card",
                    defaults={"notes": "Seed: second installment paid"},
                )
            elif status_selector == 1:
                Payment.objects.update_or_create(
                    organization=self.organization,
                    student=enrollment.student,
                    program=enrollment.program,
                    paid_on=paid_on,
                    amount=Decimal("150.00"),
                    paid_via="cash",
                    defaults={"notes": "Seed: partial payment"},
                )

    def _seed_badges(self, students, programs):
        from badges.models import BadgeCategory

        badge_data = [
            {
                "name": "Robotics Foundations",
                "category": BadgeCategory.BASICS,
                "level": 1,
                "description": "Completed introductory robotics concepts and safety training.",
                "skills_required": "Basic understanding of robot components and safety protocols.",
                "how_to_earn": "Attend all 3 foundations sessions and pass the safety quiz.",
            },
            {
                "name": "Robotics Foundations",
                "category": BadgeCategory.BASICS,
                "level": 2,
                "description": "Demonstrated proficiency in advanced robotics fundamentals.",
                "skills_required": "Gear ratios, torque calculations, and basic sensor integration.",
                "how_to_earn": "Complete the mid-season technical assessment.",
            },
            {
                "name": "CAD Design",
                "category": BadgeCategory.DESIGN,
                "level": 1,
                "description": "Created a functional 3D model of a robot subsystem.",
                "skills_required": "Fusion 360 or SolidWorks basics, sketch creation, and extrusion.",
                "how_to_earn": "Submit a CAD model of a drivetrain subsystem reviewed by a mentor.",
            },
            {
                "name": "Programming",
                "category": BadgeCategory.SOFTWARE,
                "level": 1,
                "description": "Wrote and deployed code to control a robot drivetrain.",
                "skills_required": "Java or Python basics, motor control, and joystick input.",
                "how_to_earn": "Demonstrate autonomous and teleop code on the practice robot.",
            },
            {
                "name": "Programming",
                "category": BadgeCategory.SOFTWARE,
                "level": 2,
                "description": "Implemented autonomous path planning and sensor-based decision making.",
                "skills_required": "PID control, path following, and vision processing.",
                "how_to_earn": "Score above threshold in the autonomous challenge at scrimmages.",
            },
            {
                "name": "Team Spirit",
                "category": BadgeCategory.GENERAL,
                "level": 1,
                "description": "Demonstrated outstanding teamwork and positive attitude.",
                "skills_required": "N/A",
                "how_to_earn": "Nominated by peers and confirmed by mentors.",
            },
            {
                "name": "Safety Expert",
                "category": BadgeCategory.GENERAL,
                "level": 1,
                "description": "Completed advanced safety training and served as a safety captain.",
                "skills_required": "All foundational safety modules plus lockout/tagout procedures.",
                "how_to_earn": "Pass the advanced safety exam and serve as safety captain at 2 events.",
            },
            {
                "name": "Outreach Champion",
                "category": BadgeCategory.GENERAL,
                "level": 1,
                "description": "Led community outreach events to inspire the next generation of STEM leaders.",
                "skills_required": "Public speaking, event planning, and demonstrated community impact.",
                "how_to_earn": "Organize and lead at least 2 outreach events with documented attendance.",
            },
        ]

        badges = []
        for data in badge_data:
            badge, _ = Badge.objects.update_or_create(
                organization=self.organization,
                name=data["name"],
                level=data["level"],
                defaults={
                    "organization": self.organization,
                    "category": data["category"],
                    "description": data["description"],
                    "skills_required": data["skills_required"],
                    "how_to_earn": data["how_to_earn"],
                },
            )
            badges.append(badge)

        # Find a mentor user to award badges
        User = get_user_model()
        organization_users = User.objects.filter(
            organization_memberships__organization=self.organization,
            organization_memberships__is_active=True,
        ).distinct()
        mentor_user = organization_users.filter(is_staff=True).first()
        if not mentor_user:
            mentor_user = organization_users.first()

        if badges:
            # Award badges to the first few students
            award_map = {
                0: [
                    0,
                    3,
                    5,
                ],  # Ava: Robotics Foundations L1, Programming L1, Team Spirit
                1: [0, 1, 2, 5],  # Mia: Robotics Foundations L1+L2, CAD L1, Team Spirit
                2: [
                    0,
                    3,
                    6,
                ],  # Zoe: Robotics Foundations L1, Programming L1, Safety Expert
                3: [
                    0,
                    1,
                    4,
                    7,
                ],  # Lila: Robotics Foundations L1+L2, Programming L2, Outreach Champion
                4: [0, 5],  # Nora: Robotics Foundations L1, Team Spirit
                5: [0, 2, 5],  # Ruby: Robotics Foundations L1, CAD L1, Team Spirit
            }

            # Find a program with badges enabled to link the awards context
            badges_program = None
            for p in programs:
                if p.has_feature("badges"):
                    badges_program = p
                    break

            for student_idx, badge_indices in award_map.items():
                if student_idx < len(students):
                    student = students[student_idx]
                    for badge_idx in badge_indices:
                        if badge_idx < len(badges):
                            StudentBadge.objects.get_or_create(
                                organization=self.organization,
                                student=student,
                                badge=badges[badge_idx],
                                defaults={"awarded_by": mentor_user},
                            )

    def _seed_vendors(self):
        vendor_data = [
            {
                "name": "McMaster-Carr",
                "website": "https://www.mcmaster.com",
                "notes": "Industrial hardware, fast shipping.",
            },
            {
                "name": "Amazon",
                "website": "https://www.amazon.com",
            },
            {
                "name": "AndyMark",
                "website": "https://www.andymark.com",
                "notes": "FIRST Robotics parts and kits.",
            },
            {
                "name": "VEX Robotics",
                "website": "https://www.vexrobotics.com",
                "notes": "VEX parts and motors.",
            },
            {
                "name": "REV Robotics",
                "website": "https://www.revrobotics.com",
                "notes": "REV build system and electronics.",
            },
            {
                "name": "Digi-Key",
                "website": "https://www.digikey.com",
                "contact_email": "sales@digikey.com",
                "notes": "Electronic components.",
            },
            {
                "name": "Adafruit",
                "website": "https://www.adafruit.com",
                "notes": "Electronics, sensors, and breakout boards.",
            },
            {
                "name": "Home Depot",
                "website": "https://www.homedepot.com",
                "notes": "Lumber, fasteners, and tools.",
            },
        ]
        for vendor in vendor_data:
            Vendor.objects.update_or_create(
                organization=self.organization,
                name=vendor["name"],
                defaults={
                    "organization": self.organization,
                    "website": vendor.get("website", ""),
                    "contact_email": vendor.get("contact_email", ""),
                    "contact_phone": vendor.get("contact_phone", ""),
                    "notes": vendor.get("notes", ""),
                },
            )

    def _seed_shipping_carriers(self):
        carriers = [
            {
                "name": "UPS",
                "tracking_url_template": "https://www.ups.com/track?track=yes&trackNums={number}",
            },
            {
                "name": "FedEx",
                "tracking_url_template": "https://www.fedex.com/fedextrack/?trknbr={number}",
            },
            {
                "name": "USPS",
                "tracking_url_template": "https://tools.usps.com/go/TrackConfirmAction?tLabels={number}",
            },
        ]
        for carrier in carriers:
            ShippingCarrier.objects.update_or_create(
                organization=self.organization,
                name=carrier["name"],
                defaults={
                    "organization": self.organization,
                    "tracking_url_template": carrier["tracking_url_template"],
                },
            )

    def _seed_attendance(self, programs, students, today):
        from attendance.models import AttendanceEvent, AttendanceSession

        program = next(
            (item for item in programs if item.active),
            programs[0] if programs else None,
        )
        if not program:
            return

        for idx, student in enumerate(students[:6]):
            day = today - timedelta(days=idx + 1)
            check_in = timezone.make_aware(datetime.combine(day, time(17, 0)))
            check_out = None
            if idx < 5:
                check_out = check_in + timedelta(hours=2)

            check_in_event, _ = AttendanceEvent.objects.update_or_create(
                organization=self.organization,
                program=program,
                student=student,
                adult=None,
                event_type=AttendanceEvent.IN,
                source=f"seed_db_student_{student.pk}_in",
                defaults={
                    "occurred_at": check_in,
                    "notes": "Seeded attendance check-in",
                },
            )
            check_out_event = None
            if check_out:
                check_out_event, _ = AttendanceEvent.objects.update_or_create(
                    organization=self.organization,
                    program=program,
                    student=student,
                    adult=None,
                    event_type=AttendanceEvent.OUT,
                    source=f"seed_db_student_{student.pk}_out",
                    defaults={
                        "occurred_at": check_out,
                        "notes": "Seeded attendance check-out",
                    },
                )

            duration_minutes = (
                int((check_out - check_in).total_seconds() // 60) if check_out else 0
            )
            AttendanceSession.objects.update_or_create(
                organization=self.organization,
                program=program,
                student=student,
                opened_by_event=check_in_event,
                defaults={
                    "check_in": check_in,
                    "check_out": check_out,
                    "duration_minutes": duration_minutes,
                    "opened_by_event": check_in_event,
                    "closed_by_event": check_out_event,
                },
            )

    def _seed_outreach(self, programs, students, adults, today):
        from outreach.models import (
            OutreachEvent,
            OutreachLocation,
            OutreachMentorSignup,
            OutreachShift,
            OutreachSignup,
        )

        program = next(
            (item for item in programs if item.active),
            programs[0] if programs else None,
        )
        if not program or not students:
            return

        location, _ = OutreachLocation.objects.get_or_create(
            organization=self.organization,
            name=f"Seed Community Center {self.organization.pk}",
            address=f"{self.organization.pk} Sample Way, Pittsburgh, PA 15213",
        )
        event_data = [
            ("Past Robotics Demo", today - timedelta(days=14)),
            ("Upcoming Robotics Workshop", today + timedelta(days=14)),
        ]
        shifts = []
        for name, event_date in event_data:
            event, _ = OutreachEvent.objects.get_or_create(
                organization=self.organization,
                name=name,
                defaults={
                    "program": program,
                    "location_name": location.name,
                    "location_address": location.address,
                    "description": "Seeded community outreach event for testing.",
                },
            )
            shift = (
                OutreachShift.objects.filter(
                    organization=self.organization,
                    event=event,
                    start_time=time(10, 0),
                    end_time=time(12, 0),
                )
                .order_by("pk")
                .first()
            )
            if shift:
                shift.date = event_date
                shift.max_champions = 2
                shift.max_helpers = 8
                shift.save(update_fields=["date", "max_champions", "max_helpers"])
            else:
                shift = OutreachShift.objects.create(
                    organization=self.organization,
                    event=event,
                    date=event_date,
                    start_time=time(10, 0),
                    end_time=time(12, 0),
                    max_champions=2,
                    max_helpers=8,
                )
            shifts.append(shift)

        past_shift, upcoming_shift = shifts
        past_start = timezone.make_aware(
            datetime.combine(past_shift.date, past_shift.start_time)
        )
        OutreachSignup.objects.update_or_create(
            organization=self.organization,
            student=students[0],
            shift=past_shift,
            defaults={
                "role": OutreachSignup.CHAMPION,
                "checked_in_at": past_start,
                "checked_out_at": past_start + timedelta(hours=2),
            },
        )
        OutreachSignup.objects.get_or_create(
            organization=self.organization,
            student=students[1],
            shift=upcoming_shift,
            defaults={"role": OutreachSignup.CHAMPION},
        )
        OutreachSignup.objects.get_or_create(
            organization=self.organization,
            student=students[2],
            shift=upcoming_shift,
            defaults={"role": OutreachSignup.HELPER},
        )
        if adults["mentors"]:
            OutreachMentorSignup.objects.get_or_create(
                organization=self.organization,
                adult=adults["mentors"][0],
                shift=upcoming_shift,
            )

    def _seed_travel(self, programs, students, adults, today):
        from travel.models import (
            TravelCompetitionRSVP,
            TravelCostOption,
            TravelDeparture,
            TravelEvent,
            TravelMentorSignup,
            TravelParentChaperoneSignup,
            TravelSignup,
        )

        program = next(
            (item for item in programs if item.active),
            programs[0] if programs else None,
        )
        if not program or not students:
            return

        start_date = today + timedelta(days=45)
        travel_event, _ = TravelEvent.objects.update_or_create(
            organization=self.organization,
            program=program,
            name="Seed Regional Robotics Championship",
            defaults={
                "start_date": start_date,
                "end_date": start_date + timedelta(days=2),
                "travel_fee_due_date": start_date - timedelta(days=14),
                "is_competition": True,
                "has_organized_travel": True,
                "needs_hotel": True,
                "requires_departure": True,
                "hotel_room_count": 4,
                "location_name": "Sample Convention Center",
                "location_address": "200 Example Road, Pittsburgh, PA 15213",
                "description": "Seeded multi-day trip with transportation and hotel planning.",
            },
        )
        departure, _ = TravelDeparture.objects.update_or_create(
            organization=self.organization,
            event=travel_event,
            label="Team Bus",
            defaults={
                "leave_date": start_date,
                "leave_time": time(7, 0),
                "meeting_location": "Robotics Lab parking lot",
            },
        )
        required_cost, _ = TravelCostOption.objects.get_or_create(
            organization=self.organization,
            event=travel_event,
            name="Bus and hotel",
            defaults={
                "amount": Decimal("125.00"),
                "is_required": True,
                "sort_order": 1,
            },
        )
        optional_cost, _ = TravelCostOption.objects.get_or_create(
            organization=self.organization,
            event=travel_event,
            name="Team dinner",
            defaults={
                "amount": Decimal("18.00"),
                "is_required": False,
                "default_selected": True,
                "sort_order": 2,
            },
        )

        for idx, student in enumerate(students[:4]):
            signup, _ = TravelSignup.objects.get_or_create(
                organization=self.organization,
                student=student,
                event=travel_event,
                defaults={
                    "departure": departure if idx < 2 else None,
                    "status": (
                        TravelSignup.DECLINED if idx == 3 else TravelSignup.INTERESTED
                    ),
                },
            )
            signup.cost_items.add(required_cost)
            if idx % 2 == 0:
                signup.cost_items.add(optional_cost)

        if adults["mentors"]:
            TravelMentorSignup.objects.get_or_create(
                organization=self.organization,
                adult=adults["mentors"][0],
                event=travel_event,
                defaults={"departure": departure, "is_driver": True},
            )
        if adults["parents"]:
            TravelParentChaperoneSignup.objects.get_or_create(
                organization=self.organization,
                adult=adults["parents"][0],
                event=travel_event,
                defaults={"departure": departure},
            )

        local_event, _ = TravelEvent.objects.update_or_create(
            organization=self.organization,
            program=program,
            name="Seed Local Robotics Scrimmage",
            defaults={
                "start_date": today + timedelta(days=20),
                "end_date": today + timedelta(days=20),
                "is_competition": True,
                "has_organized_travel": False,
                "needs_hotel": False,
                "location_name": "Community Robotics Lab",
                "location_address": "300 Sample Street, Pittsburgh, PA 15213",
            },
        )
        for student, response in zip(
            students[:2],
            (TravelCompetitionRSVP.YES, TravelCompetitionRSVP.NO),
        ):
            TravelCompetitionRSVP.objects.get_or_create(
                organization=self.organization,
                event=local_event,
                student=student,
                defaults={"response": response},
            )


def _seed_orders(programs, organization):
    """Seed a few item requests and one grouped order as demo data.

    Skipped entirely if order data already exists so re-running seed_db
    never duplicates or regroups requests.
    """
    if (
        Order.objects.filter(organization=organization).exists()
        or OrderItem.objects.filter(organization=organization).exists()
    ):
        return
    User = get_user_model()
    organization_users = User.objects.filter(
        organization_memberships__organization=organization,
        organization_memberships__is_active=True,
    ).distinct()
    mentor_user = organization_users.filter(is_staff=True).first()
    if not mentor_user:
        mentor_user = organization_users.first()
    if not mentor_user:
        return
    program = next(
        (p for p in programs if p.has_feature("orders")),
        programs[0] if programs else None,
    )
    if not program:
        return

    item_data = [
        ("2mm hex driver", "3", "6.50", "https://www.andymark.com"),
        ("Zip ties (100 ct)", "2", "5.00", "https://www.mcmaster.com"),
        ("Spark MAX motor controller", "1", "99.00", "https://www.revrobotics.com"),
        ("5V regulator", "2", "3.25", "https://www.digikey.com"),
        ("VEX claw mechanism", "1", "32.00", "https://www.vexrobotics.com"),
    ]
    items = []
    for i, (name, qty, price, url) in enumerate(item_data):
        item, _ = OrderItem.objects.get_or_create(
            organization=organization,
            item_name=name,
            requested_by=mentor_user,
            order=None,
            defaults={
                "organization": organization,
                "program": program,
                "quantity": qty,
                "unit_price": price,
                "url": url,
                "team": Team.objects.filter(organization=organization)
                .order_by("pk")
                .first(),
            },
        )
        items.append(item)

    vendor = Vendor.objects.filter(organization=organization).first()
    order = Order.objects.create(
        organization=organization,
        program=program,
        vendor=vendor,
        vendor_name=vendor.name if vendor else "",
        vendor_url=vendor.website if vendor else "",
        created_by=mentor_user,
        notes="Demo order — group more items from the Requests list as needed.",
        shipping_carrier=ShippingCarrier.objects.filter(
            organization=organization
        ).first(),
        shipping_cost=Decimal("12.99"),
        tax=Decimal("6.34"),
        tracking_number="1Z999AA10123456784",
    )
    OrderItem.objects.filter(
        organization=organization,
        pk__in=[i.pk for i in items[:3]],
    ).update(order=order)


def _seed_clearances(adult, paca, patch, fbi, expires, organization):
    """Create BackgroundCheck rows for an adult, one per type."""
    types = {
        "patch": BackgroundCheckType.objects.filter(
            organization=organization, name__icontains="State Police"
        ).first(),
        "paca": BackgroundCheckType.objects.filter(
            organization=organization, name__icontains="Child Abuse"
        ).first(),
        "fbi": BackgroundCheckType.objects.filter(
            organization=organization, name__icontains="FBI"
        ).first(),
    }
    if not all(types.values()):
        for item in BackgroundCheckType.DEFAULT_PA_TYPES:
            bct, _ = BackgroundCheckType.objects.get_or_create(
                organization=organization,
                name=item["name"],
                defaults={
                    "description": item["description"],
                    "validity_years": item["validity_years"],
                    "applies_to_students": item["applies_to_students"],
                    "applies_to_mentors": item["applies_to_mentors"],
                    "applies_to_lead_mentors": item["applies_to_lead_mentors"],
                    "applies_to_parents": item["applies_to_parents"],
                    "applies_to_alumni": item["applies_to_alumni"],
                    "student_min_age_by_date": item.get("student_min_age_by_date"),
                    "student_min_age_cutoff_date": item.get(
                        "student_min_age_cutoff_date"
                    ),
                    "student_min_age_during_program": item.get(
                        "student_min_age_during_program"
                    ),
                    "display_order": item["display_order"],
                    "is_active": True,
                },
            )
            if "State Police" in item["name"]:
                types["patch"] = bct
            elif "Child Abuse" in item["name"]:
                types["paca"] = bct
            elif "FBI" in item["name"]:
                types["fbi"] = bct

    mappings = [
        (types["patch"], patch),
        (types["paca"], paca),
        (types["fbi"], fbi),
    ]
    for check_type_obj, cleared in mappings:
        if check_type_obj:
            BackgroundCheck.objects.update_or_create(
                organization=organization,
                check_type=check_type_obj,
                adult=adult,
                defaults={
                    "organization": organization,
                    "cleared": cleared,
                    "obtained_date": expires if cleared else None,
                },
            )


def _seed_calendars(programs, today, organization):
    """Seed default calendar feeds and initial events for development."""
    from datetime import datetime, time, timedelta

    from django.utils import timezone

    from calendar_feeds.models import CalendarEvent, CalendarFeed, CalendarFeedACL
    from calendar_feeds.sources.outreach import initial_sync as outreach_sync
    from calendar_feeds.sources.travel import initial_sync as travel_sync

    flagship = next(
        (p for p in programs if p.active), programs[0] if programs else None
    )

    # 1. Public Feed
    public_feed, _ = CalendarFeed.objects.update_or_create(
        organization=organization,
        slug="gos-public",
        defaults={
            "organization": organization,
            "name": "Girls of Steel Public Events",
            "description": "Public workshops, open houses, and community demos.",
            "color": "#198754",
            "visibility": CalendarFeed.VISIBILITY_ANONYMOUS,
            "source_type": CalendarFeed.SOURCE_MANUAL,
            "is_active": True,
        },
    )

    # 2. General Team Meetings Feed
    team_feed, _ = CalendarFeed.objects.update_or_create(
        organization=organization,
        slug="team-meetings",
        defaults={
            "organization": organization,
            "name": "Team Meetings & Workshops",
            "description": (
                "General team meetings, build sessions, and workspace open hours."
            ),
            "color": "#0d6efd",
            "visibility": CalendarFeed.VISIBILITY_MEMBERS,
            "source_type": CalendarFeed.SOURCE_MANUAL,
            "program": flagship,
            "is_active": True,
        },
    )
    for role, (r, w) in [
        ("Mentor", (True, True)),
        ("Parent", (True, False)),
        ("Student", (True, False)),
        ("Alumni", (False, False)),
    ]:
        CalendarFeedACL.objects.update_or_create(
            organization=organization,
            feed=team_feed,
            role=role,
            defaults={"organization": organization, "can_read": r, "can_write": w},
        )

    # 3. Mentors & Leadership Feed
    mentor_feed, _ = CalendarFeed.objects.update_or_create(
        organization=organization,
        slug="mentors-calendar",
        defaults={
            "organization": organization,
            "name": "Mentors & Staff Calendar",
            "description": (
                "Mentor strategy sessions, registration deadlines, and planning meetings."
            ),
            "color": "#6f42c1",
            "visibility": CalendarFeed.VISIBILITY_MEMBERS,
            "source_type": CalendarFeed.SOURCE_MANUAL,
            "is_active": True,
        },
    )
    for role, (r, w) in [
        ("Mentor", (True, True)),
        ("Parent", (False, False)),
        ("Student", (False, False)),
        ("Alumni", (False, False)),
    ]:
        CalendarFeedACL.objects.update_or_create(
            organization=organization,
            feed=mentor_feed,
            role=role,
            defaults={"organization": organization, "can_read": r, "can_write": w},
        )

    # 4. Outreach Feed
    outreach_feed, _ = CalendarFeed.objects.update_or_create(
        organization=organization,
        slug="outreach-feed",
        defaults={
            "organization": organization,
            "name": "Outreach Events",
            "description": "Auto-synced outreach shifts and community demos.",
            "color": "#20c997",
            "visibility": CalendarFeed.VISIBILITY_MEMBERS,
            "source_type": CalendarFeed.SOURCE_OUTREACH,
            "program": flagship,
            "is_active": True,
        },
    )
    outreach_sync(outreach_feed)

    # 5. Travel & Competitions Feed
    travel_feed, _ = CalendarFeed.objects.update_or_create(
        organization=organization,
        slug="travel-feed",
        defaults={
            "organization": organization,
            "name": "Competitions & Travel",
            "description": "Auto-synced competition trips and departures.",
            "color": "#fd7e14",
            "visibility": CalendarFeed.VISIBILITY_MEMBERS,
            "source_type": CalendarFeed.SOURCE_TRAVEL,
            "program": flagship,
            "is_active": True,
        },
    )
    travel_sync(travel_feed)

    # Add sample recurring team meeting if no events on team_feed
    if not team_feed.events.exists():
        start_time = timezone.make_aware(
            datetime.combine(today + timedelta(days=2), time(18, 0)),
            timezone.UTC,
        )
        CalendarEvent.objects.create(
            organization=organization,
            feed=team_feed,
            title="Weekly Team Build Session",
            description="All students and mentors assemble in the shop for subsystem builds.",
            start_datetime=start_time,
            end_datetime=start_time + timedelta(hours=2, minutes=30),
            location="Robotics Lab, Room 102",
            rrule_ical="FREQ=WEEKLY;BYDAY=TH;COUNT=20",
        )

    if not public_feed.events.exists():
        pub_start = timezone.make_aware(
            datetime.combine(today + timedelta(days=10), time(10, 0)),
            timezone.UTC,
        )
        CalendarEvent.objects.create(
            organization=organization,
            feed=public_feed,
            title="Girls of Steel Annual Open House",
            description="Public STEM demos, robot showcase, and team Q&A for prospective students and families.",
            start_datetime=pub_start,
            end_datetime=pub_start + timedelta(hours=4),
            location="Main Hall & Maker Space",
        )

    if not mentor_feed.events.exists():
        m_start = timezone.make_aware(
            datetime.combine(today + timedelta(days=4), time(19, 0)),
            timezone.UTC,
        )
        CalendarEvent.objects.create(
            organization=organization,
            feed=mentor_feed,
            title="Monthly Mentor Strategy & Alignment",
            description="Curriculum planning, student progress reviews, and season logistics.",
            start_datetime=m_start,
            end_datetime=m_start + timedelta(hours=1, minutes=30),
            location="Conference Room B / Zoom",
            rrule_ical="FREQ=MONTHLY;COUNT=12",
        )
