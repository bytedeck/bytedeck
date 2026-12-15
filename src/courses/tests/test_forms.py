import datetime

from django import forms
from django.contrib.auth import get_user_model
from django.urls import reverse
from django_select2.forms import Select2Widget
from model_bakery import baker

from badges.forms import BadgeAssertionForm
from competencies.models import Competency
from courses.forms import BlockForm, CourseForm, CourseStudentForm, CourseStudentStaffForm, SemesterForm
from courses.models import Block, Course, CourseStudent, Semester
from hackerspace_online.tests.utils import ByteDeckTenantTestCase
from quest_manager.forms import SubmissionQuickReplyFormStudent
from siteconfig.models import SiteConfig

User = get_user_model()


class CourseStudentFormTest(ByteDeckTenantTestCase):
    """Which semester a student registering for a course can join (issue #2157 Phase 3)."""

    def test_semester_field__offers_every_open_semester(self):
        """A deck can run course groups on different calendars (#1781), so registration offers
        every open semester and the student says which one they are joining, not just the one
        the deck's pointer names."""
        pointed_at = SiteConfig.get().active_semester
        # Explicit dates, earlier than the deck's semester. Left to its default, first_day would be
        # the day the test runs, which ties with the deck's semester only when both are made on the
        # same date: on a run that crosses midnight this one would be the newer, and the list would
        # come back reversed (#2725). The name keeps a failure readable, since both semesters would
        # otherwise print as the same month.
        other = baker.make(
            Semester, status=Semester.Status.OPEN, name='Earlier term',
            first_day=pointed_at.first_day - datetime.timedelta(days=200),
            last_day=pointed_at.last_day - datetime.timedelta(days=200),
        )

        form = CourseStudentForm()

        # newest term first
        self.assertEqual(list(form.fields['semester'].queryset), [pointed_at, other])

    def test_semester_field__defaults_to_the_decks_own_semester(self):
        """The choices are listed newest term first, so a deck running an older semester
        alongside a newer one would otherwise offer the newer one by default and quietly put
        students in the wrong cohort. The deck's own semester is preselected instead."""
        older = SiteConfig.get().active_semester
        baker.make(
            Semester, status=Semester.Status.OPEN,
            first_day=older.first_day + datetime.timedelta(days=200),
            last_day=older.last_day + datetime.timedelta(days=200),
        )

        form = CourseStudentForm()

        self.assertEqual(form.fields['semester'].initial, older.pk)
        self.assertEqual(form['semester'].value(), older.pk)

    def test_semester_field__an_existing_registration_keeps_its_own_semester(self):
        """Editing a registration shows the semester it is actually in, not the deck's default:
        a staff correction to the group must not silently move the student's term."""
        other_semester = baker.make(Semester, status=Semester.Status.OPEN)
        registration = baker.make(
            CourseStudent, user=baker.make(User), course=baker.make(Course),
            semester=other_semester, block=baker.make(Block),
        )

        form = CourseStudentForm(instance=registration)

        self.assertEqual(form['semester'].value(), other_semester.pk)

    def test_semester_field__leaves_out_semesters_that_are_not_open(self):
        """Students join a semester that is running: one still being set up or already archived
        is not something to register into."""
        baker.make(Semester, status=Semester.Status.UPCOMING)
        baker.make(Semester, status=Semester.Status.ARCHIVED)

        form = CourseStudentForm()

        self.assertEqual(list(form.fields['semester'].queryset), [SiteConfig.get().active_semester])

    def test_semester_field__stays_visible_under_simple_registration_when_several_are_open(self):
        """Simplified registration hides a field only when there is nothing to choose. With two
        semesters open there is a real choice, so the student is asked rather than silently
        landing in whichever one the form happened to default to."""
        config = SiteConfig.get()
        config.simplified_course_registration = True
        config.save()
        baker.make(Semester, status=Semester.Status.OPEN)

        form = CourseStudentForm(student_registration=True)

        self.assertNotIsInstance(form.fields['semester'].widget, forms.HiddenInput)

    def test_semester_field__hidden_under_simple_registration_when_only_one_is_open(self):
        """The usual deck runs one semester, and then there is nothing to ask: the field stays
        hidden and defaults to it."""
        config = SiteConfig.get()
        config.simplified_course_registration = True
        config.save()

        form = CourseStudentForm(student_registration=True)

        self.assertIsInstance(form.fields['semester'].widget, forms.HiddenInput)


class CourseStudentStaffFormTest(ByteDeckTenantTestCase):
    """The registration form as staff edit an existing registration (issue #2507)."""

    def _registration(self, status):
        """A registration in a semester with the given status."""
        return baker.make(
            CourseStudent, user=baker.make(User), course=baker.make(Course),
            block=baker.make(Block), semester=baker.make(Semester, status=status),
        )

    def test_semester_field__offers_the_registrations_own_archived_semester(self):
        """A semester is archived while its registrations live on, and a field that does not
        offer its own current value can never validate, so a past registration could not be
        edited at all."""
        registration = self._registration(Semester.Status.ARCHIVED)

        form = CourseStudentStaffForm(instance=registration)

        self.assertIn(registration.semester, form.fields['semester'].queryset)

    def test_semester_field__still_offers_every_open_semester(self):
        """Keeping the registration's own semester must not cost the choices that were already
        there: a registration can still be moved between the terms that are running."""
        another = baker.make(Semester, status=Semester.Status.OPEN)
        registration = self._registration(Semester.Status.ARCHIVED)

        form = CourseStudentStaffForm(instance=registration)

        self.assertIn(SiteConfig.get().active_semester, form.fields['semester'].queryset)
        self.assertIn(another, form.fields['semester'].queryset)

    def test_semester_field__leaves_out_other_semesters_that_are_not_open(self):
        """Only this registration's own semester is added back. An archived semester some other
        registration is in is still not somewhere to move this one."""
        someone_elses = baker.make(Semester, status=Semester.Status.ARCHIVED)
        registration = self._registration(Semester.Status.ARCHIVED)

        form = CourseStudentStaffForm(instance=registration)

        self.assertNotIn(someone_elses, form.fields['semester'].queryset)

    def test_semester_field__unchanged_for_a_registration_in_an_open_semester(self):
        """The usual case is a registration in a running term, where its own semester is among
        the open ones already and nothing is added."""
        registration = self._registration(Semester.Status.OPEN)

        form = CourseStudentStaffForm(instance=registration)

        self.assertEqual(
            set(form.fields['semester'].queryset), set(Semester.objects.open()),
        )


class BlockFormTest(ByteDeckTenantTestCase):
    """The group form's Current Teacher field."""

    def test_current_teacher__is_a_searchable_dropdown(self):
        """The teacher is picked from a select2 dropdown, which can be typed into to find one, as
        the app's other choices of a user are."""
        self.assertIsInstance(BlockForm().fields['current_teacher'].widget, Select2Widget)

    def test_current_teacher__lists_the_teachers_alphabetically(self):
        """The teachers are listed by username, whatever their case, rather than in the order their
        accounts were made, and students are not offered."""
        for username in ('zara', 'Amir', 'bea'):
            User.objects.create_user(username, is_staff=True)
        User.objects.create_user('a_student')

        teachers = [label for value, label in BlockForm().fields['current_teacher'].choices if value]

        self.assertIn('Amir', teachers)
        self.assertNotIn('a_student', teachers)
        self.assertEqual(teachers, sorted(teachers, key=str.lower))


class SemesterFormTest(ByteDeckTenantTestCase):
    """Validation tests for SemesterForm (the staff create/update semester form)."""

    def test_clean__last_day_before_first_day(self):
        """A semester whose last day falls before its first day is rejected with an error
        on the last_day field (the date-math methods assume a forward range)."""
        form = SemesterForm(data={'name': '', 'first_day': '2024-02-01', 'last_day': '2024-01-01'})
        self.assertFalse(form.is_valid())
        self.assertIn('last_day', form.errors)

    def test_clean__forward_or_single_day_range_is_valid(self):
        """A forward date range is accepted, including a single-day semester where the
        first and last day are equal."""
        form = SemesterForm(data={'name': '', 'first_day': '2024-01-01', 'last_day': '2024-02-01'})
        self.assertTrue(form.is_valid())

        form = SemesterForm(data={'name': '', 'first_day': '2024-01-01', 'last_day': '2024-01-01'})
        self.assertTrue(form.is_valid())


class XPCourseChoiceMixinTest(ByteDeckTenantTestCase):
    """The shared "which course does this XP count toward?" question (issue #2440).

    The forms that carry the mixin are tested where they live; what belongs here is that both
    of them ask it the same way, since the whole point of the mixin is one wording and one
    control wherever the question comes up.
    """

    @classmethod
    def setUpTestData(cls):
        """Register a student in two courses, so the question has something to ask about."""
        cls.student = baker.make(User)
        cls.maths = baker.make(Course, title='Maths')
        cls.art = baker.make(Course, title='Art')
        for course in (cls.maths, cls.art):
            baker.make(
                CourseStudent, user=cls.student, course=course, block=baker.make(Block),
                semester=SiteConfig.get().active_semester,
            )

    def test_registration_field__is_asked_the_same_way_on_every_form_that_carries_it(self):
        """A student handing in a quest and a teacher granting a badge see the same question."""
        for form in (SubmissionQuickReplyFormStudent(student=self.student), BadgeAssertionForm(student=self.student)):
            with self.subTest(form=type(form).__name__):
                self.assertEqual(form.fields['registration'].label, 'Which course should this XP be awarded to?')
                # the label asks the whole question, so nothing repeats it underneath
                self.assertEqual(form.fields['registration'].help_text, '')
                self.assertIsInstance(form.fields['registration'].widget, Select2Widget)

    def test_registration_field__hands_its_choices_to_the_dropdown(self):
        """The widget is swapped in after the field is built, so the courses and the "split
        evenly" choice have to reach it: a select2 with no choices would render empty."""
        form = SubmissionQuickReplyFormStudent(student=self.student)

        self.assertCountEqual(
            [str(label) for value, label in form.fields['registration'].widget.choices],
            ['Split evenly between my courses', str(self.maths), str(self.art)],
        )


class CourseFormCompetencySetTest(ByteDeckTenantTestCase):
    """ The course form's competency set: a choice of the deck's imported competency sets. """

    def setUp(self):
        """ Turn competencies on and give the deck competencies from two sets, plus one in none. """
        config = SiteConfig.get()
        config.enable_competencies = True
        config.full_clean()
        config.save()
        baker.make(Competency, course='ADST 9')
        baker.make(Competency, course='ADST 9')
        baker.make(Competency, course='core')
        baker.make(Competency, course='')
        self.teacher = baker.make(get_user_model(), is_staff=True)

    def test_competency_set__offers_the_decks_competency_sets(self):
        """ The choices are each official course label the deck's competencies carry, once each,
        alphabetically, after a blank choice """
        choices = CourseForm().fields['competency_set'].choices

        self.assertEqual(choices, [('', '---------'), ('ADST 9', 'ADST 9'), ('core', 'core')])

    def test_competency_set__keeps_a_set_whose_competencies_are_gone(self):
        """ A course's set stays on offer after its competencies are gone, so saving keeps it """
        course = baker.make(Course, competency_set='Media Design 10')

        self.assertIn(('Media Design 10', 'Media Design 10'), CourseForm(instance=course).fields['competency_set'].choices)

    def test_competency_set__left_off_when_disabled(self):
        """ With competencies off the field isn't on the form, and saving keeps the course's set """
        course = baker.make(Course, title='Design 9', competency_set='ADST 9')
        config = SiteConfig.get()
        config.enable_competencies = False
        config.full_clean()
        config.save()

        form = CourseForm(instance=course, data={'title': 'Design 9', 'xp_for_100_percent': 1000, 'active': True})

        self.assertNotIn('competency_set', form.fields)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().competency_set, 'ADST 9')

    def test_course_update__saves_the_competency_set(self):
        """ A course named its own way is given a competency set on its edit page, and the course
        list shows it (as a link to the course's competency matrix) """
        course = baker.make(Course, title='Hackerspace Design')
        self.client.force_login(self.teacher)

        response = self.client.post(reverse('courses:course_update', args=[course.pk]), data={
            'title': 'Hackerspace Design', 'xp_for_100_percent': 1000, 'uses_marks': True, 'active': True,
            'competency_set': 'ADST 9',
        })

        self.assertRedirects(response, reverse('courses:course_list'))
        course.refresh_from_db()
        self.assertEqual(course.competency_set, 'ADST 9')
        matrix = f"{reverse('competencies:matrix')}?course={course.pk}"
        link = f'<a href="{matrix}" title="See this course\'s students by competency">ADST 9</a>'
        self.assertContains(self.client.get(reverse('courses:course_list')), link)
