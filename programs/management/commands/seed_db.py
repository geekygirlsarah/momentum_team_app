from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from badges.models import Badge, StudentBadge
from orders.models import Order, OrderItem, ShippingCarrier, Vendor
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

    def handle(self, *args, **options):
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
        _seed_orders(programs)
        _seed_calendars(programs, today)

        self.stdout.write(self.style.SUCCESS("Successfully seeded database"))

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
            district, _ = SchoolDistrict.objects.get_or_create(name=district_name)
            school_obj, _ = School.objects.update_or_create(
                name=school["name"], defaults={"district": district}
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
                key=feature["key"], defaults=feature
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
                name=blueprint["name"], defaults=program_fields
            )
            program_obj.features.set(
                [features[key] for key in blueprint["feature_keys"] if key in features]
            )
            programs.append(program_obj)

        return programs

    def _seed_adults(self, this_year):
        parent_data = [
            ("Marie", "Curie"),
            ("Rosalind", "Franklin"),
            ("Katherine", "Johnson"),
            ("Ada", "Lovelace"),
            ("Grace", "Hopper"),
            ("Chien-Shiung", "Wu"),
            ("Lise", "Meitner"),
            ("Emmy", "Noether"),
            ("Rita", "LeviMontalcini"),
            ("Mae", "Jemison"),
            ("Jane", "Goodall"),
            ("Tu", "Youyou"),
        ]

        parents = []
        for idx, (first_name, last_name) in enumerate(parent_data, start=1):
            email = f"seed.parent{idx}@gos.example"
            parent, _ = Adult.objects.update_or_create(
                personal_email=email,
                defaults={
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
                "legal_first_name": "Sally",
                "last_name": "Ride",
                "email": "seed.mentor1@gos.example",
                "paca": True,
                "patch": True,
                "fbi": True,
                "expires": date(this_year + 1, 12, 31),
            },
            {
                "legal_first_name": "Barbara",
                "last_name": "McClintock",
                "email": "seed.mentor2@gos.example",
                "paca": True,
                "patch": True,
                "fbi": False,
                "expires": date(this_year + 1, 12, 31),
            },
            {
                "legal_first_name": "Hypatia",
                "last_name": "Alexandria",
                "email": "seed.mentor3@gos.example",
                "paca": True,
                "patch": False,
                "fbi": False,
                "expires": date(this_year + 1, 12, 31),
            },
            {
                "legal_first_name": "Vera",
                "last_name": "Rubin",
                "email": "seed.mentor4@gos.example",
                "paca": True,
                "patch": True,
                "fbi": True,
                "expires": date(this_year, 11, 1),
            },
        ]

        mentors = []
        for mentor_info in mentor_data:
            mentor, _ = Adult.objects.update_or_create(
                personal_email=mentor_info["email"],
                defaults={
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
            )
            mentors.append(mentor)

        alumni_data = [
            {
                "legal_first_name": "Hedy",
                "last_name": "Lamarr",
                "personal_email": "seed.alumni1@gos.example",
                "college": "Carnegie Mellon University",
                "field_of_study": "Electrical Engineering",
            },
            {
                "legal_first_name": "Dorothy",
                "last_name": "Vaughan",
                "personal_email": "seed.alumni2@gos.example",
                "college": "University of Pittsburgh",
                "field_of_study": "Computer Science",
            },
        ]

        alumni = []
        for alumnus in alumni_data:
            alum, _ = Adult.objects.update_or_create(
                personal_email=alumnus["personal_email"],
                defaults={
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
            "Curie",
            "Franklin",
            "Johnson",
            "Lovelace",
            "Hopper",
            "Wu",
        ]

        parent_pool = adults["parents"]
        for idx, first_name in enumerate(first_names):
            family_index = idx // 2
            last_name = family_last_names[family_index]
            primary_contact = parent_pool[(family_index * 2) % len(parent_pool)]
            secondary_contact = parent_pool[(family_index * 2 + 1) % len(parent_pool)]
            graduation_year = this_year + (idx % 6) + 1

            student, _ = Student.objects.update_or_create(
                personal_email=f"seed.student{idx + 1}@gos.example",
                defaults={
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
                adult=primary_contact,
                student=student,
                defaults={"relationship_to_student": "parent"},
            )
            AdultStudentRelationship.objects.get_or_create(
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
                program=program,
                name="Registration",
                defaults={
                    "amount": registration_amount,
                    "effective_date": program.start_date,
                    "due_date": program.start_date,
                },
            )
            Fee.objects.update_or_create(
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
                    student=enrollment.student,
                    program=enrollment.program,
                    paid_on=paid_on,
                    amount=materials_amount,
                    paid_via="credit_card",
                    defaults={"notes": "Seed: second installment paid"},
                )
            elif status_selector == 1:
                Payment.objects.update_or_create(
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
                name=data["name"],
                level=data["level"],
                defaults={
                    "category": data["category"],
                    "description": data["description"],
                    "skills_required": data["skills_required"],
                    "how_to_earn": data["how_to_earn"],
                },
            )
            badges.append(badge)

        # Find a mentor user to award badges
        User = get_user_model()
        mentor_user = User.objects.filter(is_staff=True).first()
        if not mentor_user:
            mentor_user = User.objects.first()

        if mentor_user and badges:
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
                name=vendor["name"],
                defaults={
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
                name=carrier["name"],
                defaults={"tracking_url_template": carrier["tracking_url_template"]},
            )


def _seed_orders(programs):
    """Seed a few item requests and one grouped order as demo data.

    Skipped entirely if order data already exists so re-running seed_db
    never duplicates or regroups requests.
    """
    if Order.objects.exists() or OrderItem.objects.exists():
        return
    User = get_user_model()
    mentor_user = User.objects.filter(is_staff=True).first() or (User.objects.first())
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
            item_name=name,
            requested_by=mentor_user,
            order=None,
            defaults={
                "program": program,
                "quantity": qty,
                "unit_price": price,
                "url": url,
                "team": Team.objects.order_by("?").first(),
            },
        )
        items.append(item)

    vendor = Vendor.objects.first()
    order = Order.objects.create(
        program=program,
        vendor=vendor,
        vendor_name=vendor.name if vendor else "",
        vendor_url=vendor.website if vendor else "",
        created_by=mentor_user,
        notes="Demo order — group more items from the Requests list as needed.",
        shipping_carrier=ShippingCarrier.objects.first(),
        shipping_cost=Decimal("12.99"),
        tax=Decimal("6.34"),
        tracking_number="1Z999AA10123456784",
    )
    OrderItem.objects.filter(pk__in=[i.pk for i in items[:3]]).update(order=order)


def _seed_clearances(adult, paca, patch, fbi, expires):
    """Create BackgroundCheck rows for an adult, one per type."""
    from organizations.models import Organization

    org = (
        getattr(adult, "organization", None)
        or Organization.objects.filter(slug="gos").first()
    )

    types = {
        "patch": BackgroundCheckType.objects.filter(
            organization=org, name__icontains="State Police"
        ).first(),
        "paca": BackgroundCheckType.objects.filter(
            organization=org, name__icontains="Child Abuse"
        ).first(),
        "fbi": BackgroundCheckType.objects.filter(
            organization=org, name__icontains="FBI"
        ).first(),
    }
    if not all(types.values()):
        for item in BackgroundCheckType.DEFAULT_PA_TYPES:
            bct, _ = BackgroundCheckType.objects.get_or_create(
                organization=org,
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
                check_type=check_type_obj,
                adult=adult,
                defaults={
                    "organization": org,
                    "cleared": cleared,
                    "obtained_date": expires if cleared else None,
                },
            )


def _seed_calendars(programs, today):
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
        slug="gos-public",
        defaults={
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
        slug="team-meetings",
        defaults={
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
            feed=team_feed, role=role, defaults={"can_read": r, "can_write": w}
        )

    # 3. Mentors & Leadership Feed
    mentor_feed, _ = CalendarFeed.objects.update_or_create(
        slug="mentors-calendar",
        defaults={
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
            feed=mentor_feed, role=role, defaults={"can_read": r, "can_write": w}
        )

    # 4. Outreach Feed
    outreach_feed, _ = CalendarFeed.objects.update_or_create(
        slug="outreach-feed",
        defaults={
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
        slug="travel-feed",
        defaults={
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
            feed=mentor_feed,
            title="Monthly Mentor Strategy & Alignment",
            description="Curriculum planning, student progress reviews, and season logistics.",
            start_datetime=m_start,
            end_datetime=m_start + timedelta(hours=1, minutes=30),
            location="Conference Room B / Zoom",
            rrule_ical="FREQ=MONTHLY;COUNT=12",
        )
