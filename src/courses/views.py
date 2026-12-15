import json
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import ValidationError
from django.shortcuts import Http404, HttpResponse, get_object_or_404, redirect, render, reverse
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.utils import timezone
from django.utils.html import format_html
from django.utils.text import slugify
from django.utils.safestring import mark_safe
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView
from django.views.generic.edit import CreateView, DeleteView, UpdateView
from django.template.loader import render_to_string
from django.http import JsonResponse

from hackerspace_online.decorators import staff_member_required, xml_http_request_required

from announcements.models import Announcement
from quest_manager.models import QuestSubmission
from siteconfig.models import SiteConfig
from tags.models import get_user_tags_and_xp, get_quest_submission_by_tag, get_badge_assertion_by_tags
from djcytoscape.models import CytoScape
from notifications.models import Notification
# from .forms import ProfileForm
from tenant.views import NonPublicOnlyViewMixin, non_public_only_view
from djcytoscape.views import UpdateMapMessageMixin

from .forms import (
    BlockForm, CourseForm, CourseStudentForm, CourseStudentStaffForm, MarkRangeForm, RankForm, SemesterForm,
    ExcludedDateFormset, ExcludedDateFormsetHelper, ProficiencyScaleForm, class_days_changed,
)
from .models import Block, Course, CourseStudent, ExcludedDate, Rank, Semester, MarkRange, semester_for
from .report_cards import group_roster, report_card_data, student_files_zip, student_key_csv, to_json

from django.db import transaction
from django.db.models import ProtectedError, Q
from django.db.models.functions import Greatest

import numpy


# Create your views here.
@non_public_only_view
@login_required
def mark_calculations(request, user_id=None):
    """Show a student how their mark was worked out, course by course.

    Explains the arithmetic behind the number: how much XP counts toward the course this page
    is about (a student in several courses has a different amount in each, issue #2440), how
    far through the semester they are, what that projects to by the end, and the mark ranges
    they are heading for. The deck can turn the whole page off.

    Args:
        request: the HttpRequest. Its user is whose marks are shown, unless they are staff
            naming someone else.
        user_id (int): the student to show, for staff looking at somebody's marks. Students
            only ever see their own, whatever they put in the URL.

    Returns:
        HttpResponse: the rendered page, or the "turned off" notice for staff on a deck with
        mark calculations disabled.

    Raises:
        Http404: a student reached this URL on a deck with mark calculations turned off.
    """
    template_name = 'courses/mark_calculations.html'

    # Mark calculation not activated on this deck
    if not SiteConfig.get().display_marks_calculation:
        if request.user.is_staff:
            template_name = "courses/mark_calculations_deactivated.html"
            return render(request, template_name)
        else:
            # Students should be here, they must have entered URL manually
            raise Http404()

    # Only allow staff to see other student's mark page
    if user_id is not None and request.user.is_staff:
        user = get_object_or_404(User, pk=user_id)
    else:
        user = request.user

    registrations = list(CourseStudent.objects.current_courses(user))
    num_courses = len(registrations)
    # a student belongs to one semester (#1781), so their registrations all share it, and the
    # page's dates and day counts are the same whichever course is being read
    semester = registrations[0].semester if registrations else None
    fraction_complete = semester.fraction_complete() if semester else 0

    # the whole page below the marks table is about one course at a time, so each course is
    # worked out in full: its own XP, its own mark and the XP its own mark ranges call for
    # (#2743). The division between courses is one question about the student rather than one
    # per course, so it is asked once here for all of them (issue #2459).
    course_panes = [
        _course_pane(registration, xp, fraction_complete)
        for registration, xp in CourseStudent.objects.xp_across(user, registrations)
    ]

    context = {
        'user': user,
        'courses': registrations,
        'course_panes': course_panes,
        'num_courses': num_courses,
        'semester': semester,
        # every course they are in is run on XP alone, so there is no mark to explain (#403)
        'no_course_uses_marks': num_courses > 0 and not any(pane['uses_marks'] for pane in course_panes),
    }
    return render(request, template_name, context)


def _course_markranges(course):
    """The mark ranges a course's marks are read against, one per grade boundary, lowest first.

    These are the course's own ranges plus the ones assigned to no course, which apply to every
    course. A course run on XP alone has no percentage, so it has none (#403).

    Args:
        course (Course or None): the course.

    Returns:
        list[MarkRange]: the active ranges for the course.
    """
    if not (course and course.uses_marks):
        return []
    return list(
        MarkRange.objects.filter(active=True)
        .filter(Q(courses=course) | Q(courses=None))
        .order_by('minimum_mark').distinct('minimum_mark')
    )


def _mark_lines(course, days_in_semester):
    """The line the XP Progress chart draws for each of a course's mark ranges.

    They are worked out on the server, so a line rounds a mark exactly as the rest of the app
    does: on today's date each line is at the XP that Mark Calculations lists for its range
    (#2826).

    Args:
        course (Course or None): the course being charted.
        days_in_semester (int): the semester's class days.

    Returns:
        list[dict]: for each range, lowest first, its minimum `mark` and its `xp` on each class
        day from the first.
    """
    return [
        {"mark": markrange.minimum_mark, "xp": markrange.xp_to_reach_by_day(course.xp_for_100_percent, days_in_semester)}
        for markrange in _course_markranges(course)
    ]


def _course_pane(registration, xp, fraction_complete):
    """Everything the mark page's tab for one course is written from.

    A student in several courses has a different amount of XP in each (issue #2440), so the
    explanation is a different sum per course rather than one sum that leaves the others out.
    Its mark ranges differ too: a range can be assigned to particular courses, and the XP any
    of them calls for is a fraction of that course's own total (#2743).

    Args:
        registration (CourseStudent): the course to answer for.
        xp (float): the XP counting toward it, already divided out for every one of the
            student's registrations at once.
        fraction_complete (float): how far through the semester it is, for working out the XP
            each mark range calls for by today.

    Returns:
        dict: the registration, its course, that course's XP, mark and average per class day,
        whether it has a mark at all, and its mark ranges each carrying an `xp_needed`.
    """
    course = registration.course
    # a course run on XP alone has no percentage, so no mark and no ranges to head for (#403)
    uses_marks = bool(course and course.uses_marks)

    markranges = _course_markranges(course)
    for markrange in markranges:
        # the XP that first gives a mark shown as the range's minimum, so a student holding it
        # is at the range (#2826)
        markrange.xp_needed = markrange.xp_to_reach(course.xp_for_100_percent, fraction_complete)

    return {
        'registration': registration,
        'course': course,
        'xp': xp,
        'mark': registration.mark(xp=xp),
        'xp_per_day_ave': registration.xp_per_day_ave(xp=xp),
        'uses_marks': uses_marks,
        'markranges': markranges,
    }


@method_decorator(staff_member_required, name='dispatch')
class MarkRangeList(NonPublicOnlyViewMixin, ListView):
    model = MarkRange


@method_decorator(staff_member_required, name='dispatch')
class MarkRangeCreate(NonPublicOnlyViewMixin, CreateView):
    model = MarkRange
    form_class = MarkRangeForm
    success_url = reverse_lazy('courses:markranges')

    def get_context_data(self, **kwargs):

        kwargs['heading'] = 'Create New Mark Range'
        kwargs['submit_btn_value'] = 'Create'

        return super().get_context_data(**kwargs)


@method_decorator(staff_member_required, name='dispatch')
class MarkRangeUpdate(NonPublicOnlyViewMixin, UpdateView):
    model = MarkRange
    form_class = MarkRangeForm
    success_url = reverse_lazy('courses:markranges')

    def get_context_data(self, **kwargs):

        kwargs['heading'] = 'Update Mark Range'
        kwargs['submit_btn_value'] = 'Update'

        return super().get_context_data(**kwargs)


@method_decorator(staff_member_required, name='dispatch')
class MarkRangeDelete(NonPublicOnlyViewMixin, DeleteView):
    model = MarkRange
    success_url = reverse_lazy('courses:markranges')


class RankList(NonPublicOnlyViewMixin, LoginRequiredMixin, ListView):
    model = Rank

    def get_context_data(self, **kwargs):
        """Add the map link for every rank on the page in a single query.

        The template calls rank.get_map() for each row; without pre-population
        that is one CytoScape query per rank. This fetches all rank maps at
        once and stores each on its rank as `_map_cached`, which get_map()
        reads. Returns the standard ListView context.
        """
        context = super().get_context_data(**kwargs)

        from django.contrib.contenttypes.models import ContentType
        from djcytoscape.models import CytoScape

        rank_ct = ContentType.objects.get_for_model(Rank)
        maps_by_object_id = {
            scape.initial_object_id: scape
            for scape in CytoScape.objects.filter(initial_content_type=rank_ct)
        }
        # iterating the queryset caches its results, so the template's rows
        # are these same mutated instances; the queryset API stays intact
        for rank in context['object_list']:
            rank._map_cached = maps_by_object_id.get(rank.pk)

        return context


@method_decorator(staff_member_required, name='dispatch')
class RankCreate(NonPublicOnlyViewMixin, CreateView):
    form_class = RankForm
    model = Rank
    success_url = reverse_lazy('courses:ranks')

    def get_context_data(self, **kwargs):

        kwargs['heading'] = 'Create New Rank'
        kwargs['submit_btn_value'] = 'Create'

        return super().get_context_data(**kwargs)


@method_decorator(staff_member_required, name='dispatch')
class RankUpdate(NonPublicOnlyViewMixin, UpdateMapMessageMixin, UpdateView):
    form_class = RankForm
    model = Rank
    success_url = reverse_lazy('courses:ranks')

    def get_context_data(self, **kwargs):
        kwargs['heading'] = 'Update Rank'
        kwargs['submit_btn_value'] = 'Update'

        return super().get_context_data(**kwargs)


@method_decorator(staff_member_required, name='dispatch')
class RankDelete(NonPublicOnlyViewMixin, UpdateMapMessageMixin, DeleteView):
    model = Rank
    success_url = reverse_lazy('courses:ranks')


@method_decorator(staff_member_required, name='dispatch')
class CourseList(NonPublicOnlyViewMixin, LoginRequiredMixin, ListView):
    model = Course


@method_decorator(staff_member_required, name='dispatch')
class CourseCreate(NonPublicOnlyViewMixin, CreateView):
    form_class = CourseForm
    model = Course
    success_url = reverse_lazy('courses:course_list')

    def get_context_data(self, **kwargs):

        kwargs['heading'] = 'Create New Course'
        kwargs['submit_btn_value'] = 'Create'

        return super().get_context_data(**kwargs)


@method_decorator(staff_member_required, name='dispatch')
class CourseUpdate(NonPublicOnlyViewMixin, UpdateView):
    form_class = CourseForm
    model = Course
    success_url = reverse_lazy('courses:course_list')

    def get_context_data(self, **kwargs):
        kwargs['heading'] = 'Update Course'
        kwargs['submit_btn_value'] = 'Update'

        return super().get_context_data(**kwargs)


@method_decorator(staff_member_required, name='dispatch')
class CourseDelete(NonPublicOnlyViewMixin, DeleteView):
    model = Course
    success_url = reverse_lazy('courses:course_list')
    success_message = "Course deleted."

    def get_success_url(self) -> str:
        """Overridden to inject success message since SuccessMessageMixin doesn't work with DeleteView
        https://stackoverflow.com/questions/24822509/success-message-in-deleteview-not-shown
        """
        messages.success(self.request, self.success_message)
        return super().get_success_url()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["course"] = self.get_object()

        course_student_qs = self.get_object().coursestudent_set
        context["population"] = course_student_qs.count()
        context["populated"] = course_student_qs.exists()
        return context


@method_decorator(staff_member_required, name='dispatch')
class ArchiveStudentsHelp(NonPublicOnlyViewMixin, TemplateView):
    """Staff help page explaining how to archive students so they stop counting toward
    the deck's current-student cap (#1729 PR 4 / #1733's archiving instructions).

    Linked from the at-capacity refusal page; the reminder emails (plan PR 5) will
    link here too.
    """
    template_name = 'courses/archive_students_help.html'


class SerializedRegistrationMixin:
    """Save a registration with the one-semester rule re-checked under a lock (issue #2438).

    `CourseStudent.clean()` reads the student's other registrations while the form validates,
    which leaves a window: two registrations for the same student submitted at the same instant
    both look clean and both save, landing them in two open semesters at once, which is the
    state the rule exists to prevent.

    Locking the student's own row makes the two queue up instead, and re-running the rule after
    the lock is taken means the second one sees what the first wrote. It is refused the same
    way it would have been had it arrived a moment later: as a form error naming the semester
    the student is already in, not a crash.
    """

    def lock_student(self, user_id):
        """Take the lock that serializes this student's registrations.

        The student's own row is what has to be locked: locking their existing registrations
        would lock nothing at all for a student registering for the first time, which is
        exactly when two requests can race.

        Args:
            user_id (int): the student being registered.
        """
        User.objects.select_for_update().get(pk=user_id)

    def form_valid(self, form):
        """Save the registration, refusing it if another one beat us to this student.

        Returns:
            HttpResponse: the usual redirect on success, or the re-rendered form carrying the
            one-semester error when a registration landed while this one waited for the lock.
        """
        try:
            with transaction.atomic():
                self.lock_student(form.instance.user_id)
                form.instance.clean()
                return super().form_valid(form)
        except ValidationError as error:
            # keyed on 'semester' by CourseStudent.clean(), so it renders on that field
            form.add_error(None, error)
            return self.form_invalid(form)


class NoOpenSemesterMixin:
    """The refusal a registration view gives while the deck has no semester open (issue #2060).

    Registering anyone in a course needs a semester to register them into. With none open the
    form's semester field has no choices at all, so rendering it can only produce a submission
    that fails on `Select a valid choice`, which says nothing about the actual reason or what
    to do about it.

    Both views that create a registration check this first, before their other guards, and
    both check it on POST as well as GET: the GET-side check alone would not stop a direct
    submission to the same URL.

    Attributes:
        no_open_semester_heading (str): how the refusal page titles itself. The two views are
            refusing different things, so each names its own.
    """

    no_open_semester_heading = ''

    @staticmethod
    def no_open_semester():
        """Whether there is no semester open to register anyone into.

        Returns:
            bool: True when the deck has no open semester.
        """
        return SiteConfig.get().has_no_open_semester()

    def no_open_semester_response(self, request):
        """Render the page with the explanation in place of a form that could only fail.

        Args:
            request: the request being refused.

        Returns:
            HttpResponse: the registration template, which words the explanation for a student
            or for staff depending on who is looking.
        """
        return render(request, self.template_name, {
            'heading': self.no_open_semester_heading,
            'no_open_semester': True,
        })


@method_decorator(staff_member_required, name='dispatch')
class CourseAddStudent(SerializedRegistrationMixin, NoOpenSemesterMixin, NonPublicOnlyViewMixin, CreateView):
    model = CourseStudent
    form_class = CourseStudentForm
    template_name = 'courses/coursestudent_form.html'
    no_open_semester_heading = 'Add student to course'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        user = get_object_or_404(User, pk=self.kwargs.get('user_id'))
        kwargs['student_registration'] = False
        kwargs['instance'] = CourseStudent(user=user)
        return kwargs

    def _deck_at_capacity_for_target(self):
        """Whether the deck's current-student cap blocks the TARGET student from being added --
        the staff-side counterpart of CourseStudentCreate's guard (#1729 PR 4)."""
        from tenant.limits import can_add_current_student
        target = get_object_or_404(User, pk=self.kwargs.get('user_id'))
        return not can_add_current_student(target)

    def _deck_at_capacity_response(self, request):
        """Render the add page with the at-capacity explanation (with staff-facing links to the
        archive-students help page and the subscribe page) instead of the form."""
        return render(request, self.template_name, {'heading': 'Add student to course', 'deck_at_capacity': True})

    def get(self, request, *args, **kwargs):
        if self.no_open_semester():
            return self.no_open_semester_response(request)

        if self._deck_at_capacity_for_target():
            return self._deck_at_capacity_response(request)
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        # block the direct POST too, or the cap could be bypassed by submitting the form URL
        if self.no_open_semester():
            return self.no_open_semester_response(request)
        if self._deck_at_capacity_for_target():
            return self._deck_at_capacity_response(request)
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        # kwargs carries the validated form from form_invalid(); dropping it rebuilds an
        # unvalidated one, losing any error added to the form after it was validated
        ctx = super().get_context_data(**kwargs)
        ctx['heading'] = 'Add student to course'
        ctx['submit_btn_value'] = 'Add'
        return ctx

    def get_success_url(self):
        return reverse('profiles:profile_detail', args=(self.object.user.profile.id, ))


@method_decorator(staff_member_required, name='dispatch')
class CourseStudentUpdate(NonPublicOnlyViewMixin, UpdateView):
    model = CourseStudent
    form_class = CourseStudentStaffForm
    template_name = 'courses/coursestudent_form.html'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['student_registration'] = False
        return kwargs

    def get_context_data(self, **kwargs):
        # kwargs carries the validated form from form_invalid(); dropping it rebuilds an
        # unvalidated one, losing any error added to the form after it was validated
        ctx = super().get_context_data(**kwargs)
        ctx['heading'] = f'Update {self.object.user.username}\'s course'
        ctx['submit_btn_value'] = 'Update'
        return ctx

    def get_success_url(self):
        return reverse('profiles:profile_detail', args=[self.object.user.profile.id])


def _registration_added_message(registration):
    """What a student is told when they have been added to a course.

    Names the group and the semester alongside the course (issue #2179). A deck can run
    several courses, several groups and several semesters at once, so naming only the course
    leaves a student unable to tell which group they landed in or which term it counts toward.

    Args:
        registration (CourseStudent): the registration that was just created.

    Returns:
        str: the message, HTML-safe. The group and the semester are each left out when the
        registration has none: both are nullable, and a half-written sentence is worse than a
        shorter one.
    """
    # format_html escapes the names, which a teacher types and which reach the page through
    # the messages template's `|safe`
    parts = [format_html('You have been added to the <strong>{}</strong> course', registration.course)]
    if registration.block:
        parts.append(format_html(
            'in the <strong>{}</strong> {}',
            registration.block, SiteConfig.get().custom_name_for_group.lower(),
        ))
    if registration.semester:
        parts.append(format_html('during the <strong>{}</strong> semester', registration.semester))

    # safe because every name above went through format_html; the joining text is our own
    return mark_safe(', '.join(parts) + '.')


# Student Course Registration View
class CourseStudentCreate(SerializedRegistrationMixin, NoOpenSemesterMixin, NonPublicOnlyViewMixin,
                          SuccessMessageMixin, LoginRequiredMixin, UserPassesTestMixin, CreateView):

    def test_func(self):
        """Allow the registration view only when the student is not already actively registered
        for the current (active) semester.

        A registration left active in an old, not-yet-closed semester must not 403 them out of
        joining a course in the new semester (#1893), so the check is scoped to the active
        semester rather than any active registration.

        Returns:
            bool: True if the user may access the registration view (they are not yet actively
                registered for the active semester), False otherwise.
        """
        return not CourseStudent.objects.all_for_user_semester(
            self.request.user, SiteConfig.get().open_semester
        ).get_active().exists()

    model = CourseStudent
    form_class = CourseStudentForm
    # fields = ['semester', 'block', 'course', 'grade']
    success_url = reverse_lazy('quests:quests')
    template_name = 'courses/coursestudent_form.html'
    no_open_semester_heading = 'Join a course'

    def get_success_message(self, cleaned_data):
        """The message naming what the student just joined (issue #2179).

        Built from the saved registration rather than from a `success_message` template, so
        the deck's own word for a group can be used and the same wording serves the
        simplified-registration shortcut in get(), which has no form to interpolate.

        Args:
            cleaned_data (dict): the form's cleaned data, which this does not need.

        Returns:
            str: the message, HTML-safe.
        """
        return _registration_added_message(self.object)

    def _deck_at_capacity(self):
        """Whether the deck's current-student cap blocks this user from registering (#1729 PR 4)."""
        from tenant.limits import can_add_current_student
        return not can_add_current_student(self.request.user)

    def _deck_at_capacity_response(self, request):
        """Render the join page with the at-capacity explanation instead of the registration form.

        Placed before the simplified-registration auto-create path in get(), so a deck at its
        cap can't gain active students through the auto-create shortcut either.
        """
        return render(request, self.template_name, {'heading': 'Join a course', 'deck_at_capacity': True})

    def get(self, request, *args, **kwargs):
        if self.no_open_semester():
            return self.no_open_semester_response(request)

        if self._deck_at_capacity():
            return self._deck_at_capacity_response(request)

        # when accessing this view, check if we need a form at all, or can just create the studentcourse object using all defaults
        # if simplified_course_registration is enabled in siteconfig and all three form fields are hidden, object should be created automatically
        simpleregistration = SiteConfig.get().simplified_course_registration
        form = self.get_form()
        form_auto_create_condition = (
            simpleregistration and
            form.fields['semester'].widget.input_type == 'hidden' and
            form.fields['block'].widget.input_type == 'hidden' and
            form.fields['course'].widget.input_type == 'hidden'
        )

        if form_auto_create_condition:
            # form_auto_create_condition == True means only 1 active Semester, Block, Course object exists
            # can get active objects directly with first() and siteconfig.active_semester
            obj, created = CourseStudent.objects.get_or_create(
                    user=self.request.user,
                    semester=SiteConfig.get().open_semester,
                    block=Block.objects.filter(active=True).first(),
                    course=Course.objects.filter(active=True).first()
            )

            # after object has been created, redirect to normal success url and display the same
            # message the form path shows, built from the registration rather than form context
            if created:
                messages.success(request, _registration_added_message(obj))
            return redirect(self.success_url)
        else:
            return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        # Also block the POST: without this a student could still submit a registration into the
        # closed active semester by posting directly (the form's only semester choice) (#2060).
        if self.no_open_semester():
            return self.no_open_semester_response(request)
        # ...and the same for the capacity cap: the GET-side guard alone wouldn't stop a direct POST
        if self._deck_at_capacity():
            return self._deck_at_capacity_response(request)
        return super().post(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super(CreateView, self).get_form_kwargs()
        # student registration kwarg is an argument passed to simple_registration in forms.py
        # refer to forms.CourseStudentForm for full context
        kwargs['student_registration'] = True

        # setting kwarg field defaults for form instance is necessary for hidden fields (user, semester, course, block)
        # user is always hidden and semester always sets default, so can set both non-conditionally
        kwargs['instance'] = CourseStudent(user=self.request.user,
                                           semester=SiteConfig.get().open_semester)

        # block and course will not always be hidden or defaulted, only set kwarg defaults where already necessary (only 1 active option)
        block_qs = Block.objects.filter(active=True)
        course_qs = Course.objects.filter(active=True)

        if block_qs.count() == 1:
            kwargs['instance'].block = block_qs.first()

        if course_qs.count() == 1:
            kwargs['instance'].course = course_qs.first()

        return kwargs

    def get_context_data(self, **kwargs):
        # kwargs carries the validated form from form_invalid(); dropping it rebuilds an
        # unvalidated one, losing any error added to the form after it was validated
        ctx = super().get_context_data(**kwargs)

        ctx['submit_btn_value'] = 'Join'
        ctx['heading'] = 'Join a course'

        return ctx


@method_decorator(staff_member_required, name='dispatch')
class CourseStudentDelete(NonPublicOnlyViewMixin, DeleteView):
    model = CourseStudent

    def get_success_url(self) -> str:
        return reverse("profiles:profile_detail", args=[self.object.user.profile.id])


@method_decorator(staff_member_required, name='dispatch')
class SemesterList(NonPublicOnlyViewMixin, LoginRequiredMixin, ListView):
    model = Semester

    def get_context_data(self, **kwargs):
        """Add the open semesters, so the heading can name them all.

        The deck's pointer names only one of them, and with two cohorts running that would
        describe half the deck (issue #2157 Phase 3).

        Returns:
            dict: the standard ListView context plus `open_semesters`.
        """
        context = super().get_context_data(**kwargs)
        context['open_semesters'] = Semester.objects.open()
        return context


@method_decorator(staff_member_required, name='dispatch')
class SemesterDetail(NonPublicOnlyViewMixin, LoginRequiredMixin, DetailView):
    model = Semester


class RefuseSemesterMixin:
    """Refuse GET and POST alike when the semester they target is off limits.

    Subclasses implement refusal_message(), returning the message to show, or None to let
    the request through. The check lives in the handlers rather than in dispatch() on
    purpose: a dispatch() override runs *before* NonPublicOnlyViewMixin's, so looking the
    semester up there would query a tenant-only table on the public schema instead of
    letting that mixin raise its 404.
    """

    def refusal_message(self):
        """The reason this semester can't be acted on, or None when it can.

        Returns:
            str or None: the error message to show the user, or None to allow the request.
        """
        raise NotImplementedError

    def _refuse(self, request):
        """Turn a refusal into a redirect, or return None to let the handler run.

        Args:
            request: the request being served, to attach the message to.

        Returns:
            HttpResponse or None: a redirect to the semester list when refused.
        """
        message = self.refusal_message()
        if message is None:
            return None
        messages.error(request, message)
        return redirect('courses:semester_list')

    def get(self, request, *args, **kwargs):
        """Refuse the semester or render the page.

        Args:
            request: the incoming request.
            *args: positional URL arguments.
            **kwargs: keyword URL arguments.

        Returns:
            HttpResponse: the redirect from _refuse(), or the normal response.
        """
        return self._refuse(request) or super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        """Refuse the semester or perform the action.

        Args:
            request: the incoming request.
            *args: positional URL arguments.
            **kwargs: keyword URL arguments.

        Returns:
            HttpResponse: the redirect from _refuse(), or the normal response.
        """
        return self._refuse(request) or super().post(request, *args, **kwargs)


@method_decorator(staff_member_required, name='dispatch')
class SemesterDelete(RefuseSemesterMixin, NonPublicOnlyViewMixin, LoginRequiredMixin, DeleteView):
    """Staff-only confirm-and-delete view for a Semester.

    Two semesters are off limits, and both are refused for GET and POST alike (the delete
    template hides the form for them, but the URL is still reachable directly):

    * the active semester, whose deletion SiteConfig.active_semester blocks with
      on_delete=PROTECT anyway, so this redirects instead of crashing on the constraint;
    * an archived semester, which holds its students' final marks. Nothing points at it once
      it is archived, so only this guard stands between a stray URL and that record.
    """
    model = Semester
    success_url = reverse_lazy('courses:semester_list')
    success_message = "Semester deleted."

    ACTIVE_SEMESTER_ERROR = "The active semester can't be deleted. Activate a different semester first."
    ARCHIVED_SEMESTER_ERROR = "An archived semester can't be deleted: it holds your students' final marks."

    def refusal_message(self):
        """Whether this semester is one of the two that can't be deleted.

        Returns:
            str or None: the error message when the target is archived or is the active
            semester, otherwise None.
        """
        semester = self.get_object()
        if semester.is_archived:
            return self.ARCHIVED_SEMESTER_ERROR
        # the raw pointer, not open_semester: PROTECT blocks deleting whatever active_semester
        # references, whatever its status, so this check has to match the constraint
        if semester == SiteConfig.get().active_semester:
            return self.ACTIVE_SEMESTER_ERROR
        return None

    def form_valid(self, form):
        """Delete the semester, converting a ProtectedError from the delete itself into the
        same redirect + error: the refusal_message() pre-check can race a concurrent activation
        (another request making this semester active between the check and the delete).
        The success message is added here, after the delete succeeds, because Django calls
        get_success_url() before deleting.

        Returns:
            HttpResponse: a redirect to the semester list, with a success message when the
            deletion went through or an error message when the PROTECT constraint blocked it.
        """
        try:
            response = super().form_valid(form)
        except ProtectedError:
            messages.error(self.request, self.ACTIVE_SEMESTER_ERROR)
            return redirect('courses:semester_list')
        messages.success(self.request, self.success_message)
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        registrations = CourseStudent.objects.all_for_semester(self.object, students_only=True)
        context["registrations"] = registrations
        return context


class SemesterCreateUpdateFormsetMixin:
    formset_class = ExcludedDateFormset

    def get(self, *args, **kwargs):
        self.object = self.get_object()
        return super().get(*args, **kwargs)

    def post(self, *args, **kwargs):
        self.object = self.get_object()
        forms = [self.get_form(), self.get_formset()]
        if all(form.is_valid() for form in forms):
            return self.form_valid(*forms)
        return self.form_invalid(*forms)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs).copy()
        ctx['formset'] = kwargs.get('formset', self.get_formset())
        ctx['helper'] = ExcludedDateFormsetHelper()
        # What the page's Copy button offers to bring in, so the same holidays are not typed
        # again for every semester running alongside this one (#2648). Empty on a deck whose
        # other semesters exclude nothing, and the template then leaves the button out.
        #
        # From get_object() rather than self.object, like get_formset_queryset above: on a
        # create GET, CreateView.get sets self.object back to None after this mixin's own get
        # has set it, so the semester is only reliably reachable by asking for it again.
        ctx['other_excluded_dates'] = ExcludedDate.from_other_semesters(self.get_object())
        return ctx

    # formsets

    def get_formset_queryset(self):
        object_ = self.get_object()

        # pk is None when creating a model without saving it
        if object_.pk is None:
            return self.model.objects.none()

        return object_.excludeddate_set.all().order_by('date')

    def get_formset_kwargs(self):
        form_kwargs = super().get_form_kwargs()
        # wrong instance, therefore get rid of it
        form_kwargs.pop('instance')  # instance will be passed as a kwarg automatically by formset anyway

        form_kwargs['form_kwargs'] = {
            'semester': self.object,
        }
        return form_kwargs

    def get_formset(self):
        return self.formset_class(**self.get_formset_kwargs(), queryset=self.get_formset_queryset())

    # form

    def form_valid(self, form, formset):
        response = super().form_valid(form)  # has to be before formset.save() so CreateView can save model first (necessary for create view)
        formset.save()
        if class_days_changed(form, [formset]):
            self.object.refresh_cached_marks_on_commit()
        return response

    def form_invalid(self, form, formset):
        return self.render_to_response(self.get_context_data(form=form, formset=formset))


@method_decorator(staff_member_required, name='dispatch')
class SemesterCreate(SemesterCreateUpdateFormsetMixin, NonPublicOnlyViewMixin, LoginRequiredMixin, CreateView):
    model = Semester
    form_class = SemesterForm
    success_url = reverse_lazy('courses:semester_list')

    def get_object(self):
        return self.model()

    def get_context_data(self, **kwargs):
        kwargs['heading'] = 'Create New Semester'
        kwargs['submit_btn_value'] = 'Create'

        return super().get_context_data(**kwargs)


@method_decorator(staff_member_required, name='dispatch')
class SemesterUpdate(RefuseSemesterMixin, SemesterCreateUpdateFormsetMixin, NonPublicOnlyViewMixin, LoginRequiredMixin, UpdateView):
    """Staff-only edit view for a Semester.

    An archived semester is refused: its dates and excluded days are what its students' final
    marks were calculated from, so editing them would rewrite a finished record. The list hides
    the edit button for archived semesters, but the URL is still reachable directly.
    """
    model = Semester
    form_class = SemesterForm
    success_url = reverse_lazy('courses:semester_list')

    ARCHIVED_SEMESTER_ERROR = ("An archived semester can't be edited: its dates are what your students' "
                               "final marks were calculated from.")

    def refusal_message(self):
        """Whether this semester is archived, and so can't be edited.

        Returns:
            str or None: the error message when the target is archived, otherwise None.
        """
        return self.ARCHIVED_SEMESTER_ERROR if self.get_object().is_archived else None

    def form_valid(self, form, formset):
        """Save the semester and its excluded dates, unless it was archived in the meantime.

        The form holds the semester as it was when the page was loaded, so saving it writes
        every field back, including a status that is no longer current. Re-reading under a row
        lock closes that window: an archive committing first is seen here (and refused), and
        one arriving later waits for this save rather than being undone by it.

        Args:
            form: the validated SemesterForm.
            formset: the validated ExcludedDateFormset.

        Returns:
            HttpResponse: a redirect to the semester list, with an error message when the
            semester was archived while this edit was open.
        """
        with transaction.atomic():
            if Semester.objects.select_for_update().filter(
                pk=self.object.pk, status=Semester.Status.ARCHIVED,
            ).exists():
                messages.error(self.request, self.ARCHIVED_SEMESTER_ERROR)
                return redirect('courses:semester_list')
            return super().form_valid(form, formset)

    def get_context_data(self, **kwargs):
        kwargs['heading'] = 'Update Semester'
        kwargs['submit_btn_value'] = 'Update'

        return super().get_context_data(**kwargs)


@method_decorator(staff_member_required, name='dispatch')
class SemesterActivate(NonPublicOnlyViewMixin, LoginRequiredMixin, View):
    """Staff-only endpoint that makes the given semester the deck's active semester
    (the SiteConfig.active_semester pointer that registration, XP, and submissions run through).

    POST only: a deck-wide state change must not be triggerable by a prefetched link or a
    cross-site GET (Django's CSRF protection only covers unsafe methods), so GET returns 405.
    """
    http_method_names = ['post']

    ARCHIVED_SEMESTER_ERROR = "An archived semester can't be reopened. Create a new semester instead."

    def post(self, request, *args, **kwargs):
        """Start the semester whose pk is in the URL: open it and point
        SiteConfig.active_semester at it, so students can join a course in it.

        Archiving is one-way, so an archived semester is refused: reopening one would put
        students back into a semester whose final marks have already been recorded.

        Returns:
            HttpResponse: a redirect to the semester list (404 if the pk doesn't exist).
        """
        semester_pk = self.kwargs['pk']
        semester = get_object_or_404(Semester, pk=semester_pk)
        if semester.is_archived:
            messages.error(request, self.ARCHIVED_SEMESTER_ERROR)
            return redirect('courses:semester_list')

        SiteConfig.get().set_active_semester(semester)
        messages.success(request, f'Semester {semester} is now the active semester.')

        return redirect('courses:semester_list')


@method_decorator(staff_member_required, name='dispatch')
class BlockList(NonPublicOnlyViewMixin, LoginRequiredMixin, ListView):
    """The deck's groups, for staff.

    They come out active first and inactive after, each lot in order of name, so the groups in use
    sit together at the top. The table can still be sorted by any column in the browser; this is
    the order it opens in.
    """
    model = Block
    ordering = ['-active', 'name']


@method_decorator(staff_member_required, name='dispatch')
class BlockCreate(NonPublicOnlyViewMixin, LoginRequiredMixin, CreateView):
    model = Block
    form_class = BlockForm
    success_url = reverse_lazy('courses:block_list')

    def get_context_data(self, **kwargs):

        kwargs['heading'] = f'Create New {SiteConfig.get().custom_name_for_group}'
        kwargs['submit_btn_value'] = 'Create'

        return super().get_context_data(**kwargs)


@method_decorator(staff_member_required, name='dispatch')
class BlockUpdate(NonPublicOnlyViewMixin, LoginRequiredMixin, UpdateView):
    model = Block
    form_class = BlockForm
    success_url = reverse_lazy('courses:block_list')

    def get_context_data(self, **kwargs):

        kwargs['heading'] = f'Update {SiteConfig.get().custom_name_for_group}'
        kwargs['submit_btn_value'] = 'Update'

        return super().get_context_data(**kwargs)


@method_decorator(staff_member_required, name='dispatch')
class BlockDelete(NonPublicOnlyViewMixin, DeleteView):
    model = Block
    success_url = reverse_lazy('courses:block_list')
    success_message = "Block deleted."

    def get_success_url(self) -> str:
        """Overridden to inject success message since SuccessMessageMixin doesn't work with DeleteView
        https://stackoverflow.com/questions/24822509/success-message-in-deleteview-not-shown
        """
        messages.success(self.request, self.success_message)
        return super().get_success_url()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        course_student_qs = self.get_object().coursestudent_set
        context['population'] = course_student_qs.count()
        context['populated'] = course_student_qs.exists()
        return context


def _report_card_attachment(response, block, name, extension):
    """Have a response download as one of a group's report card files, named for the group and the day.

    Args:
        response (HttpResponse): the response holding the file.
        block (Block): the group the file is for.
        name (str): what the file is, e.g. "report-card-data".
        extension (str): the file's extension, without its dot.

    Returns:
        HttpResponse: the response, with its Content-Disposition header set.
    """
    filename = f"{name}-{slugify(block.name)}-{timezone.localdate().isoformat()}.{extension}"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@method_decorator(staff_member_required, name='dispatch')
class ReportCardData(NonPublicOnlyViewMixin, View):
    """Staff-only page offering a group's report card data: what its current students have done
    this semester, for a teacher to give to an AI model as the basis for report card comments.

    The page holds a form for the proficiency scale each student's XP is placed on
    (ProficiencyScaleForm), sent by GET with each download. The students' data, which names no
    one, comes as one file (ReportCardDataFile) or as a file per student (ReportCardStudentFiles).
    The key that says which student each code in it stands for is a download of its own
    (ReportCardKeyFile), so the data can be shared without it.

    The downloads are subclasses, since each starts the same way: find the group, read the scale,
    and show the page again with the form's errors when the scale makes no sense.
    """
    template_name = 'courses/report_card_data.html'

    def get(self, request, pk):
        """Responds for the group in the URL, on the proficiency scale in the query string.

        Args:
            request (HttpRequest): the request. Its query string holds the scale, or nothing for
                the default scale.
            pk (int): the group's pk.

        Returns:
            HttpResponse: this view's response (see respond), or the page with the form's errors
            and status 400 when the scale sent is not valid.

        Raises:
            Http404: if there is no such group.
        """
        block = get_object_or_404(Block, pk=pk)
        form = ProficiencyScaleForm(request.GET or None)
        if form.is_bound and not form.is_valid():
            return self.page(block, form, status=400)
        return self.respond(block, form)

    def respond(self, block, form):
        """What this view answers with once the group and a usable scale are in hand: the page.

        Args:
            block (Block): the group.
            form (ProficiencyScaleForm): the scale's form, valid or not sent.

        Returns:
            HttpResponse: the page.
        """
        return self.page(block, form)

    def page(self, block, form, status=200):
        """The Report card data page.

        Args:
            block (Block): the group.
            form (ProficiencyScaleForm): the scale's form, to show with its values and any errors.
            status (int): the response's HTTP status.

        Returns:
            HttpResponse: the page, saying how many students the downloads cover (an empty group
            is offered none) and, for each of their courses that uses marks, the XP that is 100%
            today, which is what a teacher choosing a scale measures it against.
        """
        roster = group_roster(block)
        targets = {}
        for _profile, registrations in roster:
            for registration in registrations:
                course = registration.course
                if course and course.uses_marks:
                    targets[(course.pk, registration.semester_id)] = (
                        course.title, round(course.xp_for_100_percent * registration.semester.fraction_complete()),
                    )
        context = {'object': block, 'form': form, 'student_count': len(roster), 'course_targets': list(targets.values())}
        return render(self.request, self.template_name, context, status=status)


class ReportCardDataFile(ReportCardData):
    """Downloads a group's report card data as JSON (see courses.report_cards.report_card_data)."""

    def respond(self, block, form):
        """Returns the data file for the group.

        Args:
            block (Block): the group.
            form (ProficiencyScaleForm): the scale's form, valid or not sent.

        Returns:
            HttpResponse: the JSON file, as a download.
        """
        response = HttpResponse(to_json(report_card_data(block, form.scale())), content_type='application/json')
        return _report_card_attachment(response, block, "report-card-data", "json")


class ReportCardStudentFiles(ReportCardData):
    """Downloads a group's report card data as a zip of one JSON file per student (see
    courses.report_cards.student_files_zip)."""

    def respond(self, block, form):
        """Returns the zip for the group.

        Args:
            block (Block): the group.
            form (ProficiencyScaleForm): the scale's form, valid or not sent.

        Returns:
            HttpResponse: the zip file, as a download.
        """
        response = HttpResponse(student_files_zip(report_card_data(block, form.scale())), content_type='application/zip')
        return _report_card_attachment(response, block, "report-card-data", "zip")


class ReportCardKeyFile(ReportCardData):
    """Downloads the key to a group's report card data as CSV (see courses.report_cards.student_key_csv)."""

    def respond(self, block, form):
        """Returns the key file for the group.

        Args:
            block (Block): the group.
            form (ProficiencyScaleForm): the scale's form, valid or not sent.

        Returns:
            HttpResponse: the CSV file, as a download.
        """
        # utf-8-sig starts the file with a byte order mark, which is what has a spreadsheet
        # read accented names as UTF-8
        content = student_key_csv(block, form.scale()).encode('utf-8-sig')
        return _report_card_attachment(HttpResponse(content, content_type='text/csv; charset=utf-8'), block, "report-card-key", "csv")


@method_decorator(staff_member_required, name='dispatch')
class SemesterArchive(RefuseSemesterMixin, NonPublicOnlyViewMixin, LoginRequiredMixin, TemplateView):
    """Staff-only two-step archive (close) of one semester.

    The semester is named in the URL rather than taken from the deck, so a deck running
    two of them can archive either one (issue #2157 Phase 3). Every count and blocker
    below belongs to that semester alone.

    GET renders a preview of everything archiving will do: how many course registrations
    get their final XP recorded (freeing those students' deck seats), how many in-progress
    quest submissions are deleted, and whether announcements will be archived, along with
    any blockers (submissions still awaiting approval, students with negative XP). POST
    performs the archive via Semester.objects.complete_semester().
    """
    template_name = 'courses/semester_archive.html'

    NOT_OPEN_ERROR = "That semester isn't open, so there is nothing to archive."

    def get_semester(self):
        """The semester this page is archiving.

        Returns:
            Semester: the one named by the URL's pk.
        """
        return get_object_or_404(Semester, pk=self.kwargs['pk'])

    def refusal_message(self):
        """Whether this semester can be archived at all.

        Returns:
            str or None: the error message when the target is not open (an upcoming
            semester has no marks to record, an archived one is already done), otherwise
            None.
        """
        return None if self.get_semester().is_open else self.NOT_OPEN_ERROR

    def get_context_data(self, **kwargs):
        """Assemble the preview counts and blockers for archiving this semester.

        Returns:
            dict: template context with the semester, the counts previewed above, the
            negative-XP users queryset, and a `blocked` flag when archiving would be
            refused (pending approvals or negative XP).
        """
        context = super().get_context_data(**kwargs)
        semester = self.get_semester()
        registrations = CourseStudent.objects.all_for_semester(semester)
        context['semester'] = semester
        context['num_registrations'] = registrations.count()
        context['num_seats_freed'] = registrations.get_students_only().count()
        # both match what archiving this semester will actually touch: another open
        # semester's in-progress work and pending approvals are left alone
        context['num_in_progress'] = QuestSubmission.objects.all_not_completed(
            active_semester_only=False,
        ).get_semester(semester).count()
        context['num_awaiting_approval'] = QuestSubmission.objects.all_awaiting_approval(semester=semester).count()
        # negative final XP comes from a negative xp_cached (final_xp = xp_cached / course count);
        # select_related the profile since the blockers list renders user.profile per row
        context['negative_xp_users'] = User.objects.filter(
            id__in=registrations.values_list('user', flat=True), profile__xp_cached__lt=0,
        ).select_related('profile')
        context['num_announcements'] = Announcement.objects.get_queryset().not_archived().not_draft().count()
        context['blocked'] = bool(context['num_awaiting_approval'] or context['negative_xp_users'])
        return context

    def post(self, request, *args, **kwargs):
        """Archive this semester: record final XP, deactivate its registrations, delete its
        in-progress submissions, and (unless opted out via the archive_announcements
        checkbox) archive announcements.

        Args:
            request: the POST request, whose archive_announcements field opts in to
                archiving announcements alongside the semester.
            *args: positional URL arguments.
            **kwargs: keyword URL arguments, including the semester's pk.

        Returns:
            HttpResponse: a redirect to the semester list with a success message, or with
            a message saying why archiving was refused (the semester is not open, its
            submissions await approval, or its students have negative XP).
        """
        # RefuseSemesterMixin.post() is shadowed by this method, so the guard is called
        # here instead: a POST to a semester that isn't open must be refused the same way
        # the GET is, rather than falling through to the sentinel below.
        refused = self._refuse(request)
        if refused:
            return refused

        sem = Semester.objects.complete_semester(self.get_semester())
        semester_warnings = {
            # refusal_message() already redirects when the target isn't open, so this only
            # comes up when another request archived it between that check and this one
            Semester.NO_OPEN_SEMESTER: self.NOT_OPEN_ERROR,
            Semester.QUEST_AWAITING_APPROVAL: "There are still quests awaiting approval. "
                                              "Can't archive the semester until they are approved or returned.",
            Semester.STUDENTS_WITH_NEGATIVE_XP: "There are some students with negative XP. Can't archive the semester until it is fixed.",
        }
        if sem in semester_warnings:
            messages.warning(request, semester_warnings[sem])
            return redirect('courses:semester_list')

        sem.reset_students_xp_cached()
        if request.POST.get('archive_announcements'):
            Announcement.objects.archive_announcements()
            announcements_note = ', and announcements have been archived'
        else:
            announcements_note = ''
        messages.success(
            request,
            f'Semester {sem} has been archived: student XP has been recorded and reset to 0, '
            f'in-progress quest submissions have been deleted{announcements_note}.'
        )
        return redirect('courses:semester_list')


def _registrations_to_chart(user, course_id):
    """A student's current registrations, and which of them the progress chart is being asked for.

    All of them, not just the one being charted: dividing a student's XP between their courses
    is one question about the whole student (issue #2440), so the answer needs the full set.

    Args:
        user: the student being charted.
        course_id: the course the request named, as a string from the POST, or None for
            whichever course comes first.

    Returns:
        tuple: (list[CourseStudent], index or None). The index picks out their registration in
        the course the request named, falling back to their first when it named no course or
        one they are not in. None when they are in no course at all, which the caller charts
        as a flat zero.
    """
    registrations = list(CourseStudent.objects.current_courses(user))
    chosen = None
    try:
        # whatever the page posted: the chart asks for no course at all when the student has
        # only one, and nothing stops a request naming something that is not an id
        named = int(course_id)
    except (TypeError, ValueError):
        named = None

    if named is not None:
        chosen = next(
            (index for index, registration in enumerate(registrations) if registration.course_id == named),
            None,
        )
    if chosen is None and registrations:
        chosen = 0
    return registrations, chosen


@xml_http_request_required
@non_public_only_view
@login_required
def ajax_progress_chart(request, user_id=0):
    """The data behind a student's XP-over-the-semester chart, as JSON for chart.js.

    Args:
        request: the ajax request; only POST returns data.
        user_id (int): the student to chart, or 0 for the logged-in user.

    Returns:
        HttpResponse: JSON with `days_in_semester` (the student's semester's total class days),
        `xp_data` (a point per class day so far, as {'x': day, 'y': xp}) and `mark_lines` (the
        charted course's mark ranges, each with its XP for every class day; see _mark_lines).
        All three are empty when there is nothing to chart: the student is in no open semester,
        or theirs has no class days behind it yet.

    Raises:
        Http404: for any method other than POST.
    """
    if user_id == 0:
        user = request.user
    else:
        user = get_object_or_404(User, pk=user_id)

    if request.method == "POST":
        # the student's own semester, not the deck's default (issue #2157 Phase 3): two
        # cohorts running on different calendars have different first days and different
        # class days, so charting one student against the other's term is the wrong graph
        # (issue #1781).
        sem = semester_for(user)

        # The course being charted (from the request, defaulting to the student's first), worked
        # out up front so the chart is told its scale even when there is nothing to plot yet: the
        # mark lines and percent axis come from the course, not the data (issue #403, #2453).
        registrations, charted = _registrations_to_chart(user, request.POST.get('course'))
        charted_course = registrations[charted].course if charted is not None else None

        if sem is None or sem.days_so_far() <= 0:
            # Nothing to plot: either the student is in no open semester, or theirs has no
            # class days behind it yet (a semester with no dates set has none at all). Hand the
            # chart an empty dataset, but still the charted course's scale, so the axis and mark
            # lines set up correctly and the response has the same shape as when there is data.
            return HttpResponse(json.dumps({
                "days_in_semester": 0,
                "xp_data": [],
                "mark_lines": [],
                "xp_for_100_percent": charted_course.xp_for_100_percent if charted_course else 0,
                "uses_marks": charted_course.uses_marks if charted_course else False,
            }), content_type='application/json')

        # the date of every class day so far, weekends and non-class days skipped, off a
        # single read of the semester's excluded days (issue #2459)
        datelist = sem.get_datetimes_by_days_since_start(range(1, sem.days_so_far() + 1))

        today = timezone.localtime()

        # SAT and SUN are always excluded by numpy.busday_offset
        # use today.date() because its a datetime.datetime object and we compare it to a DateField (returns datetime.date)
        # according to a comment inside get_datetime_by_days_since_start:
        #   "work done on weekend/holidays won't show up till Monday"
        # so on one of those days today's XP is asked for as well, to roll what was earned
        # since the last class day back onto it
        off_day = today.weekday() in [5, 6] or today.date() in sem.excluded_days()

        # A course's own line, not an even share of the student's whole total: since #2440 the
        # two are different numbers for a student who assigned their work (issue #2453).
        if charted is None:  # pragma: no cover
            # Defensive race guard, not reachable by a plain request: semester_for() just
            # found an open-semester registration for this user, and _registrations_to_chart
            # reads the same registrations, so charted only comes back None if the
            # registration is deleted between the two reads. Chart zeros rather than crash.
            xp_series = [0] * len(datelist)
            today_xp = 0
        else:
            # every date in one pass rather than a query per class day (issue #2459)
            dates = datelist + [today] if off_day else datelist
            series = CourseStudent.objects.xp_across_series(user, registrations, dates)
            xp_series = [row[charted][1] for row in series]
            # on a class day the last point is today, and there is nothing later to roll back
            today_xp = xp_series.pop() if off_day else xp_series[-1]

        # a list of dictionary data for chart.js:
        #   x: day into course (1-indexed)
        #   y: XP earned so far
        xp_data = [{'x': day + 1, 'y': xp} for day, xp in enumerate(xp_series)]

        # the last plotted day is the last valid day (usually a friday), so its total is at most
        # today's: if today is sunday, friday's total xp <= sunday's total xp
        # (if a submission is removed then will subtract from both friday and sunday xp)
        difference = today_xp - xp_data[-1]['y']
        # if true: user has earned xp during the weekend.
        # add that xp to the last valid date
        if difference > 0:
            xp_data[-1]['y'] += difference

        days_in_semester = sem.num_days()
        progress_chart = {
            "days_in_semester": days_in_semester,
            "xp_data": xp_data,
            # the charted course's own mark ranges, each line at the XP that reaches the range on
            # each class day (#2826)
            "mark_lines": _mark_lines(charted_course, days_in_semester),
            # the charted course's own scale: courses can be out of different amounts, so the
            # axis and the mark lines have to be redrawn when a student switches (issue #2453)
            "xp_for_100_percent": charted_course.xp_for_100_percent if charted_course else 0,
            # a course run on XP alone has no percentage, so the chart drops its mark lines and
            # its percent axis rather than drawing marks the student is never given (issue #403)
            "uses_marks": charted_course.uses_marks if charted_course else False,
        }
        json_data = json.dumps(progress_chart)

        return HttpResponse(json_data, content_type='application/json')
    else:
        raise Http404


@method_decorator(xml_http_request_required, name='dispatch')
class Ajax_MarkDistributionChart(NonPublicOnlyViewMixin, LoginRequiredMixin, View):
    _BINS = 10
    _BIN_WIDTH = 10

    def get(self, *args, **kwargs):
        self.user = self.get_user()
        json_data = self.get_json_data()

        return HttpResponse(json_data, content_type='application/json')

    def get_user(self):
        pk = self.kwargs['user_id']
        return get_object_or_404(User, pk=pk)

    def get_user_mark(self):
        """The mark to draw as this student's own.

        Each of a student's courses has its own mark, since work can be assigned to one of
        them (issue #2440), and the chart is read inside that course's tab on the mark page
        (issue #2743), so the course the request names decides which mark is marked out. It
        is the live mark, the same number the page prints above the chart.

        Returns:
            float: the named course's mark, or this student's cached mark when the request
            names no course they are registered in, which is the number their classmates are
            drawn from too. 0 when there is no mark either way: a course run on XP alone has
            none (issue #403), and neither has a student whose mark has never been calculated.
        """
        named = self.request.GET.get('course')
        registrations = list(CourseStudent.objects.current_courses(self.user))
        # the registration the request named, and only that one: a request naming nothing, or
        # a course this student is not in, is answered with the deck's own number for them
        # rather than with whichever course happens to come first
        charted = next(
            (index for index, registration in enumerate(registrations)
             if registration.course_id and str(registration.course_id) == named),
            None,
        )
        if charted is None:
            return self.user.profile.mark_cached or 0

        # divided once for all of the student's registrations, which is one question about
        # the student rather than one per course (issue #2459)
        xp = CourseStudent.objects.xp_across(self.user, registrations)[charted][1]
        return registrations[charted].mark(xp=xp) or 0

    def get_datasets(self):
        """query datasets for both histograms ( marks over 100% will be capped at 100% )

        The comparison group is this student's own semester, so a deck running two cohorts
        on different calendars shows each of them their own classmates' marks rather than
        both cohorts mixed together. Every classmate stands at their cached mark, the one
        number the deck keeps per student.

        Returns:
            tuple[int, list[ints]]: queried user's mark, and the marks of the other students
            in their semester (empty when they are in none).
        """
        # grab dataset
        user_mark = self.get_user_mark()
        semester = semester_for(self.user)
        student_marks = semester.get_student_mark_list(students_only=True) if semester else []
        # a student whose mark has never been calculated has mark_cached None, which has no
        # place on a distribution and which numpy can't clip against a number
        student_marks = [mark for mark in student_marks if mark is not None]
        # the user's own mark is drawn in the other histogram, so take it out of this one.
        # The list holds their cached mark, which is the deck's one number for them however
        # many courses they are in, so that is what comes out rather than the mark being
        # drawn. Only when it is there: theirs may be one of the Nones just dropped, and
        # remove() raises on a value the list doesn't hold.
        cached_mark = self.user.profile.mark_cached
        if cached_mark in student_marks:
            student_marks.remove(cached_mark)

        # limit marks, so marks > 100 can show on histogram
        user_mark = min(user_mark, 100)
        student_marks = numpy.clip(student_marks, 0, 100)

        return user_mark, student_marks

    def generate_histograms(self):
        """generates histograms

        Returns:
            tuple[list[int], list[int], list[int]]:

                for first two list in tuple:
                    histogram of values using student and queried user's marks

                last el in tuple:
                    histogram's bins in list form
        """
        user_mark, student_marks = self.get_datasets()

        # histogram length will be len(bin)-1, so bin length has to be self._BIN_SIZE+1
        bins = numpy.arange(0, self._BINS * (self._BIN_WIDTH + 1) + 1, self._BIN_WIDTH)
        student_histogram, _ = numpy.histogram(student_marks, bins=bins)
        user_histogram, _ = numpy.histogram(user_mark, bins=bins)

        return student_histogram, user_histogram, bins

    def get_json_data(self):
        student_histogram, user_histogram, bins = self.generate_histograms()

        # combine histogram
        student_histogram = numpy.add(student_histogram, user_histogram)
        # make histogram json serializable (int64 -> int)
        student_histogram = list(map(int, student_histogram))

        # this will tell use where in the student_histogram user data point was added
        user_histogram = list(user_histogram)
        user_id = user_histogram.index(max(user_histogram))

        # labels
        # 0%, 10%, 20%, ... , 100%+
        bin_labels = [str(bin_) + "%" for bin_ in bins[:len(bins) - 1]]
        bin_labels[-1] += "+"
        # last dataset (index 11) will be hidden with maintainAspectRatio=False
        # add empty label so it can show
        bin_labels.append("")

        return json.dumps({
            'labels': bin_labels,  # list[str]
            'data': {
                'user_id': user_id,  # int
                'students': student_histogram,  # list[int]
            }
        })


@method_decorator(xml_http_request_required, name='dispatch')
class Ajax_TagChart(NonPublicOnlyViewMixin, LoginRequiredMixin, View):

    def get(self, *args, **kwargs):
        self.user = self.get_user()
        json_data = self.get_json_data()

        return HttpResponse(json_data, content_type='application/json')

    def get_user(self):
        pk = self.kwargs['user_id']
        return get_object_or_404(User, pk=pk)

    def get_quest_dataset(self, user_tags):
        """  Quest dataset for chart.js to use to display bar chart for quest objects

        Args:
            user_tags (str, QS[Tag]): all tags related to user

        Returns:
            list[dict[str, list[int]]]: returns dictionary of str, list[int]
                el 0 -> str: name of quest object so we can use that as helptext label
                el 1 -> list[int]:
                    list has 2 values, 0 or xp. list[index] == 0 means that quest doesn't have tag for user_tags[index].
                    If list[index] == quest.xp then quest has tag user_tags[index]
        """
        submissions_queryset = get_quest_submission_by_tag(self.user, user_tags).order_by('quest_id', 'ordinal')

        # use this to keep track of how much xp submission has
        # since xp_earned can change if it does not meet the cut off
        submissions_xp = submissions_queryset.annotate(xp_earned=Greatest('quest__xp', 'xp_requested')).values('id', 'xp_earned')
        submissions_xp = {sub['id']: sub['xp_earned'] for sub in submissions_xp}  # convert to dict for easier access

        # change xp_earned or remove submissions if they go over max_xp
        quest_ids = submissions_queryset.filter(quest__max_xp__gt=-1).distinct('quest').values_list('quest', flat=True)
        keep_submissions_id = []
        for quest_id in quest_ids:

            submissions_for_quest = submissions_queryset.filter(quest_id=quest_id)
            current_xp_total = 0
            for submission in submissions_for_quest:
                keep_submissions_id.append(submission.id)

                # change xp earned to match max_xp cutoff
                # since all other sub after this will be 0 stop here
                if submissions_xp[submission.id] + current_xp_total > submission.quest.max_xp:
                    new_xp_amount = submission.quest.max_xp - current_xp_total
                    submissions_xp[submission.id] = new_xp_amount
                    break

                current_xp_total += submissions_xp[submission.id]

        # remove ids not in keep_submissions_id since they should have xp_earned of 0 anyway
        # exception of quest__max_xp=-1 since they dont have max xp
        submissions_queryset = submissions_queryset.filter(Q(quest__max_xp=-1) | Q(id__in=keep_submissions_id)).order_by('quest', 'ordinal')

        # formats quest_queryset for chart.js
        submission_dataset = []
        for submission in submissions_queryset:
            quest = submission.quest
            quest_tags = quest.tags.all().values_list('name', flat=True)

            # gets xp in all related to quest tags
            xp_earned = submissions_xp[submission.id]
            xp_in_tag = [xp_earned if tag in quest_tags else 0 for tag in user_tags]

            # account for ordinal in name
            name = quest.name
            if submissions_queryset.filter(quest__id=quest.id).count() > 1:
                name += f" ({submission.ordinal})"

            submission_dataset.append({'name': name, 'dataset': xp_in_tag})

        return submission_dataset

    def get_badge_dataset(self, user_tags):
        """  Badge dataset for chart.js to use to display bar chart for badge objects

        Args:
            user_tags (str, QS[Tag]): all tags related to user

        Returns:
            list[dict[str, list[int]]]: returns dictionary of str, list[int]
                el 0 -> str: name of badge object so we can use that as helptext label
                el 1 -> list[int]:
                    list has 2 values, 0 or xp. list[index] == 0 means that badge doesn't have tag for user_tags[index].
                    If list[index] == badge.xp then badge has tag user_tags[index]
        """
        # use assertions instead of badges so we can count for multiple of same assertion
        assertion_queryset = get_badge_assertion_by_tags(self.user, user_tags).order_by('badge_id', 'ordinal')

        # formats badge_queryset for chart.js
        assertion_dataset = []
        for assertion in assertion_queryset:
            badge = assertion.badge
            badge_tags = badge.tags.all().values_list('name', flat=True)

            # gets xp in all related to badge tags
            xp_in_tag = [badge.xp if tag in badge_tags else 0 for tag in user_tags]

            # account for ordinal in name
            name = badge.name
            if assertion_queryset.filter(badge__id=badge.id).count() > 1:
                name += f" ({assertion.ordinal})"

            assertion_dataset.append({'name': name, 'dataset': xp_in_tag})

        return assertion_dataset

    def get_json_data(self):
        # get names from get_user_tags_and_xp to get it in order by tag xp
        _tag_and_xp = get_user_tags_and_xp(self.user) or [('', '')]  # use 'or' so zip has a return value
        names, _ = zip(*_tag_and_xp)
        names = list(map(str, names))

        quest_dataset = self.get_quest_dataset(names)
        badge_dataset = self.get_badge_dataset(names)

        return json.dumps({
            'labels': names,  # list[str]
            'data': {
                'quest_dataset': quest_dataset,  # list[dict[str, list[int]]]
                'badge_dataset': badge_dataset,  # list[dict[str, list[int]]]
            }
        })


@method_decorator(xml_http_request_required, name='dispatch')
class Ajax_RankPopup(NonPublicOnlyViewMixin, LoginRequiredMixin, View):

    def get_latest_unread_ranked_notification(self):
        """ returns a qs of unread notifications for user with rank as target """
        notifications = Notification.objects.all_for_user(self.user).get_unread().filter(
            target_content_type=ContentType.objects.get_for_model(Rank),
            verb__contains='promoted',
        ).order_by('-timestamp').first()

        return notifications


class Ajax_OnShowRankPopup(Ajax_RankPopup):
    """ This is responsible for giving the html for 'ajaxNewRankPopup' in 'javascript.js' """

    def get(self, *args, **kwargs):
        self.user = self.request.user
        json_data = self.get_json_data()
        return JsonResponse(data=json_data)

    def get_json_data(self):
        """ returns json data for ajax request """
        rank = self.get_rank()
        show = rank is not None
        html_text = self.get_html_text(rank) if show else None

        return {
            'show': show,
            'html': html_text,
        }

    def get_html_text(self, rank):
        """ returns context filled template """
        template_name = 'courses/snippets/rank_notification_popup.html'

        user_xp = self.request.user.profile.xp_cached
        next_rank = Rank.objects.get_next_rank(user_xp)

        # rank should really only have 1 related map
        # since ranks dont have prereq
        related_map = CytoScape.objects.get_related_maps(rank).first()

        context = {
            'request': self.request,
            'earned_rank': rank,
            'earned_xp': user_xp,
            'next_rank': next_rank,
            'related_map': related_map,
        }
        return render_to_string(template_name, context)

    def get_rank(self):
        """ gets rank based on latest unread ranked notification """
        notification = self.get_latest_unread_ranked_notification()
        if not notification:
            return None

        rank = Rank.objects.get(id=notification.target_object_id)
        return rank


class Ajax_OnCloseRankPopup(Ajax_RankPopup):
    """ When user dismisses rank popup. Mark rank notifications as read """

    def get(self, *args, **kwargs):
        self.user = self.request.user

        # mark notification as read
        notification = self.get_latest_unread_ranked_notification()
        if notification:
            notification.mark_read()

        return JsonResponse(data={})
