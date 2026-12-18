"""
TEST ORGANIZATION

Each function/class-based-view has its own test class.

Within each test class, each use-case of the view has its own test method

The quick tests at the beginning can probably be removed once the full test suit is created,
or they could be moved into a `test_urls.py` module.

"""

import posixpath
import re

from bs4 import BeautifulSoup
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import NoReverseMatch, reverse
from django.http import JsonResponse
from django.utils import timezone


from unittest.mock import patch
from model_bakery import baker, recipe

from badges.models import Badge, BadgeAssertion
from courses.models import Block, Rank, Semester
from hackerspace_online.tests.utils import ByteDeckTenantTestCase, generate_form_data
from notifications.models import Notification
from quest_manager.models import Category, CommonData, Quest, QuestSubmission, XPItem
from quest_manager.forms import SubmissionFormStaff, TAQuestForm
from prerequisites.models import Prereq
from siteconfig.models import SiteConfig
from competencies.models import Competency, QuestCompetency
from comments.models import Comment, Document
from profile_manager.models import Profile
from djcytoscape.models import CytoScape
from library.utils import library_schema_context

from datetime import date, datetime, timedelta


User = get_user_model()


def create_two_test_files():
    """ returns a list of files for testing form views """
    # give it a unique name for easier testing, otherwise when re-testing,
    # the name will be appended with stuff because the file already exists
    import uuid

    from django.core.files.uploadedfile import SimpleUploadedFile
    test_filename1 = str(uuid.uuid1().hex) + ".txt"
    test_file1 = SimpleUploadedFile(test_filename1, b"file_content1", 'text/plain')
    test_filename2 = str(uuid.uuid1().hex) + ".txt"
    test_file2 = SimpleUploadedFile(test_filename2, b"file_content2", 'text/plain')

    return [test_file1, test_file2]


class QuestViewQuickTests(ByteDeckTenantTestCase):

    # includes some basic model data
    # fixtures = ['initial_data.json']

    @classmethod
    def setUpTestData(cls):
        """Create a teacher, two students (one enrolled), and a few quests shared across the tests."""
        cls.sem = SiteConfig.get().active_semester

        # need a teacher before students can be created or the profile creation will fail when trying to notify
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.test_student1 = User.objects.create_user('test_student')
        cls.test_student2 = baker.make(User)

        # put the student in a course in the active semester
        baker.make('courses.CourseStudent', user=cls.test_student1, semester=SiteConfig.get().active_semester)

        cls.quest1 = baker.make(Quest)
        cls.quest2 = baker.make(Quest)
        cls.archived_quest = baker.make(Quest, archived=True)

        # cls.sub1 = baker.make(QuestSubmission, user=cls.test_student1, quest=cls.quest1)
        # cls.sub2 = baker.make(QuestSubmission, quest=cls.quest1)

    def test_all_quest_pages__anonymous_redirected_to_login(self):
        """ If not logged in then all views should redirect to home page  """
        self.assertRedirectsLogin('quests:quests')

    def test_all_quest_pages__student_access_codes(self):
        """Students can reach their own quest pages but are forbidden from staff-only views."""
        # log in a student
        self.client.force_login(self.test_student1)

        q_pk = self.quest1.pk
        q2_pk = self.quest2.pk
        archived_quest_pk = self.archived_quest.pk

        self.assert200('quests:quests')
        self.assert200('quests:quests')
        self.assert200('quests:available')
        self.assert200('quests:available_all')
        self.assert200('quests:inprogress')
        self.assert200('quests:completed')
        self.assert200('quests:past')
        # anyone can view drafts if they figure out the url, but it will be blank for them
        self.assert200('quests:drafts')

        self.assert200('quests:quest_detail', args=[q_pk])
        self.assert200('quests:quest_detail', args=[q_pk])

        #  students shouldn't have access to these and should be redirected to login
        self.assert403('quests:approvals')
        self.assert403('quests:submitted')
        self.assert403('quests:submitted_all')
        self.assert403('quests:in_progress')
        self.assert403('quests:approved')
        self.assert403('quests:flagged')
        self.assert403('quests:quest_user_status', args=[q_pk])
        # self.assertEqual(self.client.get(reverse('quests:skipped')).status_code, 302)
        # self.assertEqual(self.client.get(reverse('quests:submitted_for_quest', args=[q_pk])).status_code, 302)
        # self.assertEqual(self.client.get(reverse('quests:returned_for_quest', args=[q_pk])).status_code, 302)
        self.assert403('quests:approved_for_quest', args=[q_pk])
        self.assert403('quests:approved_for_quest_all', args=[q_pk])
        # self.assertEqual(self.client.get(reverse('quests:skipped_for_quest', args=[q_pk])).status_code, 302)

        # summary stats
        self.assert403('quests:summary', args=[q_pk])

        self.assert302('quests:start', args=[q2_pk])
        self.assert302('quests:hide', args=[q_pk])
        self.assert302('quests:unhide', args=[q_pk])
        # skip_for_quest is POST-only (#2383); posting still 404s for a student who may not skip
        self.assertEqual(self.client.post(reverse('quests:skip_for_quest', args=[q_pk])).status_code, 404)
        self.assert403('quests:unarchive', args=[archived_quest_pk])

        self.assert403('quests:quest_prereqs_update', args=[q_pk])

        # 403 for CRUD views:
        self.assert403('quests:quest_create')
        self.assert403('quests:quest_update', args=[q_pk])
        self.assert403('quests:quest_copy', args=[q_pk])
        self.assert403('quests:quest_delete', args=[q_pk])
        self.assert403('quests:unarchive', args=[archived_quest_pk])

    def test_all_quest_pages__teacher_access_codes(self):
        """Teachers can reach the staff quest management and summary views."""
        # log in a teacher
        self.client.force_login(self.test_teacher)

        q_pk = self.quest1.pk
        q2_pk = self.quest2.pk
        archived_quest_pk = self.archived_quest.pk

        self.assert200('quests:quest_delete', args=[q2_pk])
        self.assert200('quests:quest_copy', args=[q_pk])
        self.assert200('quests:quest_user_status', args=[q_pk])
        self.assert200('quests:quest_prereqs_update', args=[q_pk])
        # unarchiving unpublishes the quest, so it lands on the Drafts tab where the quest now is
        self.assertRedirects(
            response=self.client.post(reverse('quests:unarchive', args=[archived_quest_pk])),
            expected_url=reverse('quests:drafts'),
        )

        self.assert200('quests:summary', args=[q_pk])
        self.assertEqual(self.client.get(reverse('quests:ajax_summary_histogram', args=[q_pk])).status_code, 403)  # Ajax only
        response = self.client.get(
            reverse('quests:ajax_summary_histogram', args=[q_pk]),
            data={
                "min": 0,
                "max": 100,
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',  # Ajax
        )
        self.assertEqual(response.status_code, 200)

    def test_sidebar_approvals_link__points_to_default_submitted_tab(self):
        """The sidebar 'Quest Approvals' menu button links to the default approvals view
        (the Submitted tab), not the In Progress tab. Regression test for issue #1895.
        """
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:quests'))
        content = response.content.decode()

        # grab the href of the anchor inside the sidebar's approvals menu
        match = re.search(r'id="lg-menu-approvals".*?href="([^"]+)"', content, re.DOTALL)
        self.assertIsNotNone(match, "Sidebar approvals menu not found in the rendered page")
        self.assertEqual(match.group(1), reverse('quests:approvals'))

    def test_start__creates_or_reuses_submission(self):
        """Starting a quest 404s when unavailable, otherwise creates one submission and reuses it on repeat starts."""
        # log in a student from setUp
        self.client.force_login(self.test_student1)

        # if the quest is unavailable to the student, then should get a 404 if there is no submission started yet
        # but we don't care about implementation of `is_available()` here, so just patch it to return False
        with patch('quest_manager.models.Quest.is_available', return_value=False):
            self.assert404('quests:start', args=[self.quest1.pk])

        # if the quest has not been started yet, and it's available to the student,
        # (quests created with default settings should be to students, as long as they are registered in a course)
        # then should redirect to the new submission that this view creates

        response = self.client.get(reverse('quests:start', args=[self.quest1.pk]))

        # check that a submission was created (should only be one at this point, so use `get()`
        sub = self.quest1.questsubmission_set.get(user=self.test_student1)
        # the view's response should redirect to the new submission's page
        self.assertRedirects(response, sub.get_absolute_url())

        # try it again
        response = self.client.get(reverse('quests:start', args=[self.quest1.pk]))
        # this time shouldn't work because there is already submission in progress for this quest!
        # check that there is still one (and that another wasn't created)
        self.assertEqual(self.quest1.questsubmission_set.count(), 1)
        # the view should have redirect to the same submission:
        self.assertRedirects(response, sub.get_absolute_url())

    def test_start__in_progress_message_links_the_submission(self):
        """Starting a quest already in progress names it, linked to the submission to finish (#2808)."""
        self.client.force_login(self.test_student1)
        self.client.get(reverse('quests:start', args=[self.quest1.pk]))
        sub = self.quest1.questsubmission_set.get(user=self.test_student1)

        response = self.client.get(reverse('quests:start', args=[self.quest1.pk]))

        messages = [message.message for message in get_messages(response.wsgi_request)]
        self.assertIn(
            f'You already have <strong><a href="{sub.get_absolute_url()}">{self.quest1.name}</a></strong> in progress: '
            'finish this one before starting it again.',
            messages,
        )

    def test_student_no_quests_help_text__varies_by_situation(self):
        """
            When student has no quests but have:

            Quests in the In Progress Tab:
                "You have no new quests available, but you can find some quests you have already started in your 'In Progress' tab above."

            Hidden quests:
                "You have no new quests available, but you do have hidden quests which you can view by hitting the 'Show Hidden Quests' button above."

            No in-progress and no hidden quests, but quests awaiting approval:
                "New quests will become available after your teacher approves your submission!"

            Just no quests:
                "There are currently no new quest available to you!"
        """
        url = reverse('quests:available')
        user = self.test_student1

        # login
        self.client.force_login(user)

        # condition to see any of the 4
        self.assertTrue(user.profile.has_current_course and not user.is_staff)

        # make sure no available quests
        Quest.objects.all().delete()
        self.assertFalse(Quest.objects.get_available(user).exists())

        # quest should be in 'in-progress'
        quest = baker.make(Quest)
        QuestSubmission.objects.create_submission(user, quest)

        # conditions for msg to show
        inprogress = QuestSubmission.objects.all_not_completed(user, blocking=True)  # should exist
        available = Quest.objects.get_available(user)  # should not exist
        self.assertTrue(inprogress.exists())
        self.assertFalse(available.exists())

        # check for help text
        response = self.client.get(url)
        self.assertContains(response, "No quests are available.")
        help_text = "You have no new quests available, but you can find some quests you have already started in your 'In Progress' tab above."
        self.assertContains(response, help_text)
        QuestSubmission.objects.all().delete()
        Quest.objects.all().delete()

        # awaiting quest should be in 'completed' ===
        quest_submission = baker.make(QuestSubmission, user=user, semester=SiteConfig.get().active_semester, is_completed=True, is_approved=False)

        # add different users with submissions
        [baker.make(QuestSubmission, semester=SiteConfig.get().active_semester, is_completed=True, is_approved=False) for i in range(3)]

        # check for help text
        response = self.client.get(url)
        self.assertContains(response, "No quests are available.")
        self.assertContains(response, "New quests will become available after your teacher approves your submission!")

        quest_submission.delete()

        # assert help text does not show up when no user has no awaiting approvals
        response = self.client.get(url)
        self.assertNotContains(response, "New quests will become available after your teacher approves your submission!")

        # No new quests and conditions above do not apply ===

        # assert last 3 conditions as false
        available = Quest.objects.get_available(user)
        inprogress = QuestSubmission.objects.all_not_completed(user, blocking=True)
        approval = QuestSubmission.objects.filter(user=user, is_approved=False, is_completed=True)
        self.assertFalse(available.exists())
        self.assertFalse(inprogress.exists())
        self.assertFalse(user.profile.num_hidden_quests() > 0)
        self.assertFalse(approval.exists())

        # check for help text
        response = self.client.get(url)
        self.assertContains(response, "No quests are available.")
        self.assertContains(response, "There are currently no new quest available to you!")

        # Only hidden quests #################################################
        Quest.objects.all().delete()
        # add a new quest available to the user
        quest = baker.make(Quest, name="hide me")
        # but adding a new quest won't make it appear in their available list, because the available list is cached
        # and doesn't recalculate during tests (celery tasks are not run), so let force a recalculation
        from prerequisites.tasks import update_quest_conditions_for_user
        update_quest_conditions_for_user(user.id)

        # Make sure it's available
        self.assertTrue(Quest.objects.get_available(user).exists())

        # Now hide it
        user.profile.hide_quest(quest.id)
        self.assertEqual(user.profile.num_hidden_quests(), 1)  # Sanity check that the quest is hidden

        self.assertFalse(Quest.objects.get_available(user).exists())  # Should not show up here cus hidden
        response = self.client.get(url)
        self.assertContains(response, "You have no new quests available")
        self.assertContains(response, "but you do have hidden quests which you can view by hitting the 'Show Hidden Quests' button above.")

    def test_unarchive__teacher_can_unarchive_quest(self):
        """
        Test that staff users can successfully unarchive an archived quest.

        Verifies that:
        - Staff can access the unarchive view
        - the quest's archived status is proerly cleared
        - the user is redirected to the main quests page after unarchiving
        - a success message is shown after unarchiving
        - clicking the button again (you shouldn't be able to) sends you to the main quests page
        - a message is shown after clicking the button again (you shouldn't be able to)
        """
        # Login a Teacher from setUp
        self.client.force_login(self.test_teacher)
        # Create an archived quest
        archived_quest = baker.make(Quest, archived=True)
        # Make sure it's archived
        self.assertTrue(archived_quest.archived)

        # Create the url leading to the unarchive view, same as button
        url = reverse('quests:unarchive', args=[archived_quest.id])
        # Simulate clicking the button
        response = self.client.post(url, follow=True)
        # Make sure the teacher gets redirected with the message
        self.assertRedirects(response, reverse('quests:drafts'))
        self.assertContains(response, "has been unarchived and moved to the Drafts tab.")

        # Refresh the quest
        archived_quest.refresh_from_db()
        # Make sure the quest is no longer archived
        self.assertFalse(archived_quest.archived)


class SubmissionViewTests(ByteDeckTenantTestCase):

    # includes some basic model data
    # fixtures = ['initial_data.json']

    @classmethod
    def setUpTestData(cls):
        """Create a teacher, two students, three quests, and several submissions shared across the tests."""
        User = get_user_model()

        # need a teacher before students can be created or the profile creation will fail when trying to notify
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.test_student1 = User.objects.create_user('test_student')
        cls.test_student2 = baker.make(User)
        # the registration is what makes the deck's semester theirs, so sub4 below reads as
        # their current work rather than as another term's
        baker.make(
            'courses.CourseStudent', user=cls.test_student1, course=baker.make('courses.Course'),
            semester=SiteConfig.get().active_semester,
        )

        cls.quest1 = baker.make(Quest)
        cls.quest2 = baker.make(Quest)
        cls.quest3 = baker.make(Quest, published=False)

        cls.sub1 = baker.make(QuestSubmission, user=cls.test_student1, quest=cls.quest1)
        cls.sub2 = baker.make(QuestSubmission, quest=cls.quest1)
        cls.sub3 = baker.make(QuestSubmission, quest=cls.quest2)
        cls.sub4 = baker.make(
            QuestSubmission,
            user=cls.test_student1,
            quest=cls.quest3,
            is_completed=True,
            semester=SiteConfig.get().active_semester
        )

    def test_all_submission_pages__student_access_codes(self):
        """Students can reach their own submission pages but are forbidden or 404 on others' and staff-only actions."""
        # log in a student
        self.client.force_login(self.test_student1)

        s1_pk = self.sub1.pk
        s2_pk = self.sub2.pk

        # Student's own submission
        self.assert200('quests:submission', args=[s1_pk])
        self.assert200('quests:drop', args=[s1_pk])
        self.assert200('quests:submission_past', args=[s1_pk])

        # Students shouldn't have access to these
        self.assert403('quests:flagged')

        # Student's own submission. skip is POST-only (#2383), so post to reach the view's own
        # 404 for a student who isn't allowed to skip.
        self.assertEqual(self.client.post(reverse('quests:skip', args=[s1_pk])).status_code, 404)
        self.assert403('quests:approve', args=[s1_pk])
        self.assert200('quests:submission_past', args=[s1_pk])
        self.assert403('quests:flag', args=[s1_pk])
        self.assert403('quests:unflag', args=[s1_pk])
        self.assert404('quests:complete', args=[s1_pk])

        # Not this student's submission: sent back to their own quests page, not shown someone else's work
        self.assertRedirectsQuests('quests:submission', args=[s2_pk])
        self.assertRedirectsQuests('quests:drop', args=[s2_pk])
        self.assertEqual(self.client.post(reverse('quests:skip', args=[s2_pk])).status_code, 404)
        self.assertRedirectsQuests('quests:submission_past', args=[s2_pk])
        self.assert404('quests:complete', args=[s2_pk])

        # Non existent submissions
        self.assert404('quests:submission', args=[0])
        self.assert404('quests:drop', args=[0])
        self.assertEqual(self.client.post(reverse('quests:skip', args=[0])).status_code, 404)
        self.assert404('quests:submission_past', args=[0])
        self.assert404('quests:complete', args=[0])

        # These Needs to be completed via POST
        self.assert404('quests:complete', args=[s1_pk])

    def test_submission__student_can_view_completed_submission_when_hidden(self):
        """
        Make sure user can view quest even when published is False
        and a student has a submission to it.
        """
        self.client.force_login(self.test_student1)

        s4_pk = self.sub4.pk

        self.assert200('quests:submission', args=[s4_pk])

    def test_submission_view__staff_buttons_include_completion_statuses_link(self):
        """The staff quick-link button group on the submission detail page must include
        a link to the quest's Completion Statuses page, like it does for past submissions
        and summary data (issue #1934). Students must not see the link.
        """
        status_url = reverse('quests:quest_user_status', args=[self.quest1.id])

        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))
        self.assertContains(response, status_url)

        self.client.force_login(self.test_student1)
        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))
        self.assertNotContains(response, status_url)

    def test_submission_view__both_forms_warn_about_unsaved_changes(self):
        """The student's form and the marker's form opt into the unsaved-changes guard (#2572).

        Answers, the comment box and marking feedback all sit in a form that only reaches the
        server on a submit or the 60-second autosave, so leaving the page in between loses
        whatever was typed since. `data-warn-unsaved` is the attribute the site-wide
        warn-unsaved-changes.js binds to.

        Matched inside a form tag, not anywhere on the page: base.html names the attribute in
        the HTML comment above the script, so a plain substring assertion passes on every page
        in the site whether or not any form opted in.
        """
        guarded_form = r"<form[^>]*\sdata-warn-unsaved"
        url = reverse('quests:submission', args=[self.sub1.pk])

        self.client.force_login(self.test_student1)
        self.assertRegex(self.client.get(url).content.decode(), guarded_form)

        self.client.force_login(self.test_teacher)
        self.assertRegex(self.client.get(url).content.decode(), guarded_form)

    def test_submission_view__quest_quick_reply_button_shown_when_set(self):
        """When a quest has quick_reply text, staff reviewing a submission of it get a quest-specific quick-reply button (#161)."""
        self.quest1.quick_reply = "Reminder: attach a screenshot of your working code."
        self.quest1.save()
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))
        self.assertContains(response, f'btn_quest_quick_text{self.sub1.id}')
        self.assertContains(response, "Reminder: attach a screenshot of your working code.")

    def test_submission_view__quest_quick_reply_button_shown_even_when_unset(self):
        """The quest-specific quick-reply button always shows; when unset its tooltip explains how to set it (#2114)."""
        self.quest1.quick_reply = ""
        self.quest1.save()
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))
        self.assertContains(response, f'btn_quest_quick_text{self.sub1.id}')
        self.assertContains(response, "Add quest-specific quick-reply text by changing")

    def test_submission_view__quest_quick_reply_carries_sanitized_html(self):
        """The quest's quick reply button carries its text as sanitized HTML for the page to insert,
        so a link in it is kept and anything that could run script is not; its tooltip shows the
        text without tags."""
        self.quest1.quick_reply = (
            'Please take a look at <a href="https://youtu.be/J8MH-k0Fa6Y?t=360">6:00</a> of the video.'
            '<img src="x" onerror="alert(1)">'
        )
        self.quest1.save()
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))

        self.assertContains(
            response,
            'data-quick-reply="Please take a look at &lt;a href=&quot;https://youtu.be/J8MH-k0Fa6Y?t=360&quot;&gt;6:00&lt;/a&gt; '
            'of the video.&lt;img src=&quot;x&quot;&gt;"',
        )
        self.assertNotContains(response, 'onerror')
        self.assertContains(response, 'title=\'ADD QUEST-SPECIFIC TEXT: "Please take a look at 6:00 of the video."\'')

    def test_submission_view__site_wide_quick_reply_carries_sanitized_html(self):
        """The site-wide quick reply button carries the Site Configuration's text as sanitized HTML,
        and its tooltip shows it without tags."""
        config = SiteConfig.get()
        config.submission_quick_text = 'Read the <a href="https://example.com/rubric">rubric</a> first.'
        config.save()
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))

        self.assertContains(
            response, 'data-quick-reply="Read the &lt;a href=&quot;https://example.com/rubric&quot;&gt;rubric&lt;/a&gt; first."')
        self.assertContains(response, 'title=\'ADD TEXT: "Read the rubric first." (This text can be customized')

    def test_submission_view__site_wide_quick_reply_tooltip_mentions_config(self):
        """The site-wide quick-reply button tooltip notes the text is customizable in Site Configuration (#2114)."""
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))
        self.assertContains(response, "This text can be customized in your Site Configuration.")

    def test_submission_view__student_buttons_have_tooltips(self):
        """The student's Save Draft / Submit / Drop buttons carry explanatory title tooltips (#2112).

        Native `title` (browser default popup) to match the action-button convention used elsewhere
        in the app (e.g. the staff submission and badge-detail buttons), rather than a JS tooltip.
        """
        self.quest1.published = True
        self.quest1.save()
        self.sub1.is_approved = False
        self.sub1.save()
        self.client.force_login(self.test_student1)

        response = self.assert200('quests:submission', args=[self.sub1.pk])
        # Assert each explanatory text sits inside its button's title attribute (tie the phrase to
        # the title="..." so the test can't pass on the text appearing elsewhere on the page).
        self.assertContains(
            response,
            'title="Your draft autosaves about every minute, but you can force a save now with this button.')  # Save Draft
        self.assertContains(
            response,
            'title="The quest will move to your &quot;Completed&quot; tab and your teacher will be notified')  # Submit
        self.assertContains(
            response,
            'title="Remove this quest from your &quot;In Progress&quot; tab, delete any saved draft, '
            'and it will re-appear in your Available quests tab.')  # Drop Quest

    def test_submission_view__ta_sees_copy_quest_button(self):
        """A TA viewing the full submission page gets a 'copy quest' link (#141), targeting the submission's quest."""
        self.test_student1.profile.is_TA = True
        self.test_student1.profile.save()
        self.client.force_login(self.test_student1)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))
        self.assertContains(response, reverse('quests:quest_copy', args=[self.sub1.quest.id]))

    def test_submission_view__non_ta_student_has_no_copy_button(self):
        """A regular (non-TA) student viewing the full submission page does not get the copy-quest link (#141)."""
        self.client.force_login(self.test_student1)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))
        self.assertNotContains(response, reverse('quests:quest_copy', args=[self.sub1.quest.id]))

    def test_drop__student_can_drop_completed_submission_when_hidden(self):
        """
        Make sure student can drop a submission from a quest when an admin decides
        to hide it.
        """

        self.client.force_login(self.test_student1)

        s4_pk = self.sub4.pk

        self.assert200('quests:drop', args=[s4_pk])

    def test_submission__hidden_quest_hides_submit_button(self):
        """
        Make sure that submit for approval button is hidden since it's not available
        for students to submit anymore.
        """
        self.client.force_login(self.test_student1)

        s4_pk = self.sub4.pk

        response = self.client.get(reverse('quests:submission', args=[s4_pk]))
        self.assertNotContains(response, 'Submit Quest for Approval')

    def test_submission__unavailable_quest_shows_notice_and_hides_form_for_student(self):
        """A student viewing a submission of an unpublished quest gets a "no longer available"
        notice and the (empty, useless) submission form is hidden entirely (issue #798).

        quest3/sub4 is unpublished, so the submission form has no submit button; rather than
        leave the confusing empty form, the student sees a red notice and no form panel.
        """
        self.client.force_login(self.test_student1)

        response = self.client.get(reverse('quests:submission', args=[self.sub4.pk]))
        self.assertContains(response, 'Quest No Longer Available')
        self.assertNotContains(response, 'Quest Submission Form')

    def test_submission__available_quest_shows_form_without_notice(self):
        """A published, non-archived quest still shows the submission form and no notice (issue #798)."""
        self.client.force_login(self.test_student1)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))
        self.assertContains(response, 'Quest Submission Form')
        self.assertNotContains(response, 'Quest No Longer Available')

    PAST_WORK_HEADING = 'Past Submissions and Replies'

    def test_submission__no_past_work_panel_for_a_student_with_nothing_in_it(self):
        """A student starting a quest gets no "Past Submissions and Replies" panel while it would
        be empty: no earlier submission of the quest and no replies yet (#2970)."""
        self.client.force_login(self.test_student1)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))

        self.assertNotContains(response, self.PAST_WORK_HEADING)
        self.assertNotContains(response, f"id='submission-comments-{self.quest1.id}'")

    def test_submission__past_work_panel_for_a_student_once_there_is_a_reply(self):
        """A reply on the submission brings the panel back, holding it (#2970)."""
        Comment.objects.create_comment(
            user=self.test_teacher, path=self.sub1.get_absolute_url(), text="Have another look at part 2", target=self.sub1,
        )
        self.client.force_login(self.test_student1)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))

        self.assertContains(response, self.PAST_WORK_HEADING)
        self.assertContains(response, "Have another look at part 2")

    def test_submission__no_past_work_panel_for_a_student_when_every_reply_is_flagged(self):
        """A student doesn't see flagged comments, so flagged replies alone leave the panel out (#2970)."""
        comment = Comment.objects.create_comment(
            user=self.test_teacher, path=self.sub1.get_absolute_url(), text="Flagged reply", target=self.sub1,
        )
        comment.flag()
        self.client.force_login(self.test_student1)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))

        self.assertNotContains(response, self.PAST_WORK_HEADING)

    def test_submission__past_work_panel_for_a_student_with_an_earlier_submission(self):
        """A repeat of a repeatable quest shows the panel, which links the earlier submission (#2970)."""
        quest = baker.make(Quest, max_repeats=-1)
        baker.make(QuestSubmission, user=self.test_student1, quest=quest, ordinal=1, is_completed=True, is_approved=True)
        repeat = baker.make(QuestSubmission, user=self.test_student1, quest=quest, ordinal=2)
        self.client.force_login(self.test_student1)

        response = self.client.get(reverse('quests:submission', args=[repeat.pk]))

        self.assertContains(response, self.PAST_WORK_HEADING)
        self.assertContains(response, 'Previous Submission of this Repeatable Quest')

    def test_submission__no_past_work_panel_when_the_earlier_submission_was_dropped(self):
        """A repeat whose earlier submission was dropped has nothing to link, so the page is served
        without the panel (#2970)."""
        quest = baker.make(Quest, max_repeats=-1)
        repeat = baker.make(QuestSubmission, user=self.test_student1, quest=quest, ordinal=2)
        self.client.force_login(self.test_student1)

        response = self.client.get(reverse('quests:submission', args=[repeat.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.PAST_WORK_HEADING)

    def test_submission__past_work_panel_always_shown_to_staff(self):
        """Staff keep the panel on a submission with nothing in it yet: it also carries the time the
        student took to complete the quest (#2970)."""
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:submission', args=[self.sub1.pk]))

        self.assertContains(response, self.PAST_WORK_HEADING)

    def test_submission__archived_quest_submission_is_not_viewable(self):
        """A submission of an archived quest is already not viewable (404), which matches the
        "no longer viewable" fallback the issue accepts for the archived case (issue #798).

        The QuestSubmission manager excludes archived quests from this view, so there is no empty
        form to worry about -- the page simply isn't served.
        """
        self.client.force_login(self.test_student1)

        self.quest3.archived = True
        self.quest3.save()

        self.assert404('quests:submission', args=[self.sub4.pk])

    def test_submission__drop_button_hidden_when_approved(self):
        """
        Make sure drop button is not visible when quest submission is already approved
        """
        self.client.force_login(self.test_student1)

        self.sub4.is_approved = True
        self.sub4.save()
        s4_pk = self.sub4.pk

        response = self.client.get(reverse('quests:submission', args=[s4_pk]))
        self.assertNotContains(response, 'Drop Quest')

    def test_drop__approved_submission_returns_404(self):
        """
        Make sure a student cannot drop an approved submission
        """
        self.client.force_login(self.test_student1)

        self.sub4.is_approved = True
        self.sub4.save()
        s4_pk = self.sub4.pk

        self.assert404('quests:drop', args=[s4_pk])

    def test_drop__deletes_comment_and_submission(self):
        """Ensure that the draft_comment (foreignkey to Comment object) is deleted
        when a submission is dropped. Also ensure the QuestSubmission object is deleted."""
        self.client.force_login(self.test_student1)

        draft_comment = baker.make(Comment, text="I am a test draft comment")
        draft_comment_id = draft_comment.id
        sub = baker.make(QuestSubmission, user=self.test_student1, draft_comment=draft_comment)
        sub_id = sub.id

        # drop the submission
        response = self.client.post(reverse('quests:drop', args=[sub.id]))
        self.assertEqual(response.status_code, 302)

        # check that the draft_comment and submissions were deleted
        self.assertFalse(Comment.objects.filter(id=draft_comment_id).exists())
        self.assertFalse(QuestSubmission.objects.filter(id=sub_id).exists())

    def test_drop__deletes_submission_without_draft_comment(self):
        """Dropping a submission that has no draft comment skips the comment-deletion branch
        and still deletes the submission and redirects."""
        self.client.force_login(self.test_student1)

        sub = baker.make(QuestSubmission, user=self.test_student1)
        self.assertIsNone(sub.draft_comment)

        response = self.client.post(reverse('quests:drop', args=[sub.id]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(QuestSubmission.objects.filter(id=sub.id).exists())

    def test_drop__returns_to_the_tab_it_was_dropped_from(self):
        """Drop asks to confirm first, so the confirmation carries the page it was opened from, and
        dropping goes back there (#2859)."""
        self.client.force_login(self.test_student1)
        sub = baker.make(QuestSubmission, user=self.test_student1)
        in_progress = reverse('quests:inprogress')

        confirm = self.client.get(reverse('quests:drop', args=[sub.id]), HTTP_REFERER=in_progress)
        self.assertContains(confirm, f'<input type="hidden" name="next" value="{in_progress}">', html=True)

        response = self.client.post(reverse('quests:drop', args=[sub.id]), {'next': in_progress})
        self.assertRedirects(response, in_progress, fetch_redirect_response=False)

    def test_drop__never_returns_to_the_dropped_submissions_page(self):
        """Dropped from its own page, the quest's page is gone with it, so dropping goes to the
        quest list instead."""
        self.client.force_login(self.test_student1)
        sub = baker.make(QuestSubmission, user=self.test_student1)

        confirm = self.client.get(reverse('quests:drop', args=[sub.id]), HTTP_REFERER=sub.get_absolute_url())
        self.assertIsNone(confirm.context['next'])

        response = self.client.post(reverse('quests:drop', args=[sub.id]), HTTP_REFERER=sub.get_absolute_url())
        self.assertRedirects(response, reverse('quests:quests'), fetch_redirect_response=False)

    def test_drop__a_path_relative_next_goes_to_the_quest_list(self):
        """A `next` that isn't a path from the site's root would be resolved against the drop's own
        url, a page that is gone once the quest is dropped, so dropping goes to the quest list."""
        self.client.force_login(self.test_student1)
        sub = baker.make(QuestSubmission, user=self.test_student1)

        response = self.client.post(reverse('quests:drop', args=[sub.id]), {'next': '?tab=available'})

        self.assertRedirects(response, reverse('quests:quests'), fetch_redirect_response=False)

    def test_all_submission_pages__teacher_access_codes(self):
        """Teachers can view, flag, unflag, and skip submissions, with 404s for nonexistent ones."""
        # log in a teacher
        self.client.force_login(self.test_teacher)

        s1_pk = self.sub1.pk
        # s2_pk = self.sub2.pk

        self.assert200('quests:flagged')

        # View it
        self.assert200('quests:submission', args=[s1_pk])
        # Flag it: the view updates the row, so this object has to be re-read to see it
        self.assertRedirects(
            response=self.client.get(reverse('quests:flag', args=[s1_pk])),
            expected_url=reverse('quests:approvals'),
        )
        self.sub1.refresh_from_db()
        self.assertEqual(self.sub1.flagged_by, self.test_teacher)

        # Unflag it
        self.assertRedirects(
            response=self.client.get(reverse('quests:unflag', args=[s1_pk])),
            expected_url=reverse('quests:approvals'),
        )
        self.sub1.refresh_from_db()
        self.assertIsNone(self.sub1.flagged_by)

        # self.assertEqual(self.client.get(reverse('quests:drop', args=[s1_pk])).status_code, 200)
        self.assert200('quests:submission_past', args=[s1_pk])

        # Non existent submissions
        self.assert404('quests:submission', args=[0])
        self.assert404('quests:drop', args=[0])
        self.assertEqual(self.client.post(reverse('quests:skip', args=[0])).status_code, 404)
        self.assert404('quests:submission_past', args=[0])

        # These Needs to be completed via POST
        # self.assertEqual(self.client.get(reverse('quests:complete', args=[s1_pk])).status_code, 404)
        # skipping is a staff transfer, so it returns the teacher to the approvals queue
        self.assertRedirects(
            response=self.client.post(reverse('quests:skip', args=[s1_pk])),
            expected_url=reverse('quests:approvals'),
        )
        self.assert404('quests:approve', args=[s1_pk])

    def test_submission__quest_not_visible_returns_404(self):
        """Unpublishing a quest hides an in-progress submission of it: the student gets a 404,
        because the default QuestSubmission queryset excludes unpublished quests and the view's
        fallback lookup only covers completed submissions.

        A completed submission survives the quest being unpublished and still renders (see
        test_submission__unavailable_quest_shows_notice_and_hides_form_for_student), so only
        work the student hadn't finished disappears on them.
        """
        # log in a student
        self.client.force_login(self.test_student1)

        # Unpublish quest
        self.quest1.published = False
        self.quest1.save()
        self.assertFalse(self.quest1.published)

        self.assertFalse(self.sub1.is_completed)
        self.assert404('quests:submission', args=[self.sub1.pk])

    def test_submission__xp_entered_remains_when_submission_returned(self):
        """A student's requested XP is preserved on the form after a submission is returned."""
        # log in a student
        self.client.force_login(self.test_student1)

        self.quest1.xp_can_be_entered_by_students = True
        self.quest1.save()

        self.sub1.xp_requested = 50
        self.sub1.save()

        # Return submission
        self.sub1.mark_returned()

        response = self.client.get(self.sub1.get_absolute_url())

        # the form the view built, by its own context name: the page renders it field by
        # field, so there is no crispy-rendered whole form pushing a context of its own
        self.assertEqual(
            response.context['submission_form']['xp_requested'].value(), self.sub1.xp_requested)

    def test_ajax_save_draft__ajax_get_returns_404(self):
        """An ajax GET (with no POST data) to this view returns 404."""
        self.client.force_login(self.test_student1)
        response = self.client.get(
            reverse('quests:ajax_save_draft'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_save_draft__has_changes(self):
        """Should save if there are changes in the draft text"""
        # loging required for this view
        self.client.force_login(self.test_student1)
        quest = baker.make(Quest, name="TestSaveDrafts")
        draft_comment = baker.make(Comment, text="I am a test draft comment")
        sub = baker.make(QuestSubmission,
                         user=self.test_student1,
                         quest=quest,
                         draft_comment=draft_comment)
        draft_text = "Test draft comment"
        # Send some draft data via the ajax view, which should save it.
        ajax_data = {
            'comment': draft_text,
            'submission_id': sub.id,
        }

        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data=ajax_data,
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['result'], "Draft saved")

        sub.refresh_from_db()
        self.assertEqual(draft_text, sub.draft_comment.text)  # fAILS CUS MODEL DIDN'T SAVE! aRGH..

    def test_ajax_save_draft__no_submission_draft_comment(self):
        """If a draft comment is not associated with the submission, then there is no submission in progress,
        so return 404"""
        self.client.force_login(self.test_student1)
        quest = baker.make(Quest, name="TestSaveDrafts")
        # create a submission with no draft comment
        sub = baker.make(QuestSubmission, draft_comment=None,
                         user=self.test_student1,
                         quest=quest)

        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data={
                'comment': "I am a test",
                'submission_id': sub.id,
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_save_draft__no_changes(self):
        """Should not save if there are no changes in the draft text"""
        # loging required for this view
        self.client.force_login(self.test_student1)
        quest = baker.make(Quest, name="TestSaveDrafts")
        draft_comment = baker.make(Comment, text="I am a test draft comment")
        sub = baker.make(QuestSubmission,
                         user=self.test_student1,
                         quest=quest,
                         draft_comment=draft_comment)
        draft_text = "I am a test draft comment"
        # Send the same draft data via the ajax view, which should not save it
        ajax_data = {
            'comment': draft_text,
            'submission_id': sub.id,
        }

        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data=ajax_data,
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['result'], "No changes")

        sub.refresh_from_db()
        self.assertEqual(draft_text, sub.draft_comment.text)

    def test_ajax_save_draft__blank_comment(self):
        """Should not cause an error if the comment is blank"""
        # loging required for this view
        self.client.force_login(self.test_student1)
        quest = baker.make(Quest, name="TestSaveDrafts")
        draft_comment = baker.make(Comment, text="I am a test draft comment")
        sub = baker.make(QuestSubmission,
                         user=self.test_student1,
                         quest=quest,
                         draft_comment=draft_comment,
                         )

        ajax_data = {
            # 'comment': draft_text, #  intentionally blank to ensure it does not error
            'submission_id': sub.id,
        }

        # THere was a bug where the comment was not passed then and it would throw an IntegrityError
        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data=ajax_data,
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 200)

    def _draft_xp_submission(self, xp_can_be_entered_by_students=True, **submission_kwargs):
        """A logged-in student mid-submission on a quest worth 10 XP.

        Args:
            xp_can_be_entered_by_students (bool): whether the quest offers the custom XP field.
            **submission_kwargs: extra fields for the QuestSubmission (is_approved, ...).

        Returns:
            QuestSubmission: the submission to draft-save against.
        """
        self.client.force_login(self.test_student1)
        quest = baker.make(Quest, name="Custom XP Quest", xp=10,
                           xp_can_be_entered_by_students=xp_can_be_entered_by_students)
        return baker.make(
            QuestSubmission, user=self.test_student1, quest=quest,
            draft_comment=baker.make(Comment, text="draft"), **submission_kwargs,
        )

    def _save_draft_xp(self, sub, xp_requested):
        """POST a draft save carrying an xp_requested, as the submission page does.

        Args:
            sub (QuestSubmission): the submission being drafted.
            xp_requested: the value to send, as the page would send it (a string).

        Returns:
            HttpResponse: the view's response.
        """
        return self.client.post(
            reverse('quests:ajax_save_draft'),
            data={'comment': "draft", 'submission_id': sub.id, 'xp_requested': xp_requested},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

    def test_ajax_save_draft__saves_the_custom_xp_the_student_entered(self):
        """A drafted XP is stored, so it is still there when the student comes back.

        The submission form seeds the field from sub.xp_requested, so an XP the draft did not
        store reappears as the quest's default and can be submitted without the student
        noticing it changed (#2562).
        """
        sub = self._draft_xp_submission()

        response = self._save_draft_xp(sub, '50')

        self.assertEqual(response.status_code, 200)
        sub.refresh_from_db()
        self.assertEqual(sub.xp_requested, 50)

    def test_ajax_save_draft__custom_xp_survives_to_the_reloaded_form(self):
        """The point of storing it: the submission page shows the drafted XP, not the default."""
        sub = self._draft_xp_submission()
        self._save_draft_xp(sub, '50')

        response = self.client.get(reverse('quests:submission', args=[sub.id]))

        self.assertEqual(response.context['submission_form'].initial['xp_requested'], 50)

    def test_ajax_save_draft__ignores_custom_xp_when_the_quest_does_not_offer_it(self):
        """A quest whose XP students cannot enter keeps its own value whatever is posted.

        The field is only built for quests that offer it, so a request carrying one is not
        coming from the page as rendered.
        """
        sub = self._draft_xp_submission(xp_can_be_entered_by_students=False)

        self._save_draft_xp(sub, '999')

        sub.refresh_from_db()
        self.assertEqual(sub.xp_requested, 0)

    def test_ajax_save_draft__ignores_custom_xp_once_the_submission_is_approved(self):
        """An approved submission's XP is settled, and the page stops offering the field."""
        sub = self._draft_xp_submission(is_approved=True)

        self._save_draft_xp(sub, '999')

        sub.refresh_from_db()
        self.assertEqual(sub.xp_requested, 0)

    def test_ajax_save_draft__leaves_the_stored_xp_alone_for_an_unusable_value(self):
        """Blank, non-numeric, zero and negative values leave what is already stored.

        The page sends '' whenever the field is absent, and xp_requested is a
        PositiveIntegerField, so a negative cannot be stored at all. Zero is this app's
        sentinel for "no custom XP requested", so storing it would say the same thing as
        storing nothing while destroying the number the student had already saved. An
        autosave lands mid-typing, so a box holding '0' for one keystroke is routine.
        """
        sub = self._draft_xp_submission()
        self._save_draft_xp(sub, '50')

        for unusable in ('', 'lots', '-5', '0'):
            with self.subTest(xp_requested=unusable):
                self._save_draft_xp(sub, unusable)
                sub.refresh_from_db()
                self.assertEqual(sub.xp_requested, 50)

    def test_ajax_save_draft__leaves_the_stored_xp_alone_for_a_number_too_big_to_store(self):
        """A number beyond what xp_requested can hold leaves what is stored, rather than a server error.

        The column is a PositiveIntegerField, so past 2147483647 the number cannot be stored at
        all. The draft save treats it as it treats a value that isn't a number: it keeps the XP
        already saved, and the rest of the draft still saves. Submitting the quest is where the
        student is told the number is too big.
        """
        sub = self._draft_xp_submission()
        self._save_draft_xp(sub, '50')

        response = self._save_draft_xp(sub, '2147483648')

        self.assertEqual(response.status_code, 200)
        sub.refresh_from_db()
        self.assertEqual(sub.xp_requested, 50)

    def test_ajax_save_draft__zero_xp_does_not_come_back_as_the_quest_default(self):
        """Storing zero would read back as the quest's XP, so it is never stored.

        The submission form seeds the field with `sub.xp_requested or sub.quest.xp`, so a
        stored zero is indistinguishable from never having chosen an XP: the student would
        be shown the quest's default rather than the zero they typed. Leaving the field
        alone reaches the same screen without discarding a real saved value on the way.
        """
        sub = self._draft_xp_submission()
        self._save_draft_xp(sub, '0')

        sub.refresh_from_db()
        self.assertEqual(sub.xp_requested, 0, "nothing was stored, so the field is still at its default")

        self.client.force_login(self.test_student1)
        response = self.client.get(reverse('quests:submission', args=[sub.id]))
        self.assertEqual(
            response.context['submission_form'].initial['xp_requested'], sub.quest.xp,
            "a zero reads back as the quest default, which is why it is not worth storing",
        )

    def test_ajax_save_draft__non_numeric_submission_id_returns_404(self):
        """A non-numeric submission id is a 404, not the ValueError the pk lookup would raise (a 500)."""
        self.client.force_login(self.test_student1)

        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data={'comment': "I am a test", 'submission_id': 'not-a-number'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_save_draft__missing_submission_id_returns_404(self):
        """A POST with no submission id at all is a 404 rather than a crash."""
        self.client.force_login(self.test_student1)

        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data={'comment': "I am a test"},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_save_draft__another_students_draft_is_not_overwritten(self):
        """A student can't save over another student's draft: it 404s and the draft text is unchanged."""
        self.client.force_login(self.test_student1)

        original_text = "Student 2's work in progress"
        quest = baker.make(Quest, name="TestSaveDrafts")
        draft_comment = baker.make(Comment, text=original_text)
        victims_sub = baker.make(QuestSubmission,
                                 user=self.test_student2,
                                 quest=quest,
                                 draft_comment=draft_comment)

        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data={
                'comment': "Overwritten by student 1",
                'submission_id': victims_sub.id,
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)

        draft_comment.refresh_from_db()
        self.assertEqual(original_text, draft_comment.text)

    def test_ajax_save_draft__staff_cannot_save_a_students_draft(self):
        """A draft belongs to the student writing it; staff get the marking form, not the draft form."""
        self.client.force_login(self.test_teacher)

        original_text = "Student 1's work in progress"
        quest = baker.make(Quest, name="TestSaveDrafts")
        draft_comment = baker.make(Comment, text=original_text)
        students_sub = baker.make(QuestSubmission,
                                  user=self.test_student1,
                                  quest=quest,
                                  draft_comment=draft_comment)

        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data={
                'comment': "Overwritten by a teacher",
                'submission_id': students_sub.id,
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)

        draft_comment.refresh_from_db()
        self.assertEqual(original_text, draft_comment.text)


class PaginateHelperTest(SimpleTestCase):
    """Tests for the paginate() helper's page-selection fallbacks."""

    def test_paginate__out_of_range_page_returns_last_page(self):
        """A page number past the end falls back to the last page (EmptyPage branch)."""
        from quest_manager.views import paginate
        object_list = list(range(100))  # 4 pages at the default 30 per page
        page = paginate(object_list, 9999)
        self.assertEqual(page.number, page.paginator.num_pages)


class SubmissionCompleteViewTest(ByteDeckTenantTestCase):
    """ Tests for view.py :

        def complete(request, submission_id)

        via urls.py

        url(r'^submission/(?P<submission_id>[0-9]+)/complete/$', views.complete, name='complete'),

    """

    @classmethod
    def setUpTestData(cls):
        """Create a teacher, a student, a quest, and an in-progress submission shared across the tests."""
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.test_student = User.objects.create_user('test_student')

        cls.semester = SiteConfig.get().active_semester
        # the registration is what puts the student in this semester, so the submissions
        # stamped with it count toward the XP that completing them earns
        baker.make(
            'courses.CourseStudent', user=cls.test_student, course=baker.make('courses.Course'),
            semester=cls.semester,
        )
        cls.quest = baker.make(Quest, xp=5)
        cls.draft_comment = baker.make(Comment, text="test draft comment")
        cls.sub = baker.make(QuestSubmission, user=cls.test_student, quest=cls.quest,
                             draft_comment=cls.draft_comment, semester=cls.semester)

    def setUp(self):
        """Set up a tenant-aware test client and log in the student for all tests."""
        # log in the student for all tests here
        self.client.force_login(self.test_student)

    def test_approve__grants_an_award_toward_the_submissions_course(self):
        """A badge a teacher grants while approving a quest counts toward whichever course the
        student put that quest against, so the badge and the work it recognises land together
        rather than the badge being shared across their courses (issue #2440)."""
        maths = baker.make('courses.CourseStudent', user=self.test_student, course=baker.make('courses.Course', title='Maths'),
                           block=baker.make('courses.Block'), semester=self.semester)
        badge = baker.make('badges.Badge', xp=15, badge_type=baker.make('badges.BadgeType'))
        submission = baker.make(QuestSubmission, user=self.test_student, quest=baker.make(Quest, xp=5),
                                semester=self.semester, registration=maths, is_completed=True)
        self.client.force_login(self.test_teacher)

        self.client.post(
            reverse('quests:approve', args=[submission.id]),
            data={'approve_button': True, 'comment_text': 'nice work', 'awards': [badge.pk]},
        )

        assertion = BadgeAssertion.objects.filter(user=self.test_student, badge=badge).first()
        self.assertIsNotNone(assertion, 'the badge was not granted')
        self.assertEqual(assertion.registration, maths)

    def submit_with_payload(self, quest, extra=None):
        """Hand in `quest` with an event-handler payload as the comment text.

        Args:
            quest (Quest): the quest to hand in.
            extra (dict | None): extra POST data, which decides which submission form
                the view builds.

        Returns:
            tuple[str, str]: the stored comment text, and the page a teacher then sees.
        """
        submission = baker.make(QuestSubmission, user=self.test_student, quest=quest,
                                semester=self.semester, draft_comment=baker.make(Comment, text='draft'))
        data = {'complete': True, 'comment_text': '<img src=x onerror="alert(1)">'}
        data.update(extra or {})

        self.client.force_login(self.test_student)
        self.client.post(reverse('quests:complete', args=[submission.id]), data=data, follow=True)
        stored = Comment.objects.order_by('-id').first()

        self.client.force_login(self.test_teacher)
        page = self.client.get(reverse('quests:submission', args=[submission.id]), follow=True)
        return stored.text, page.content.decode()

    def test_complete__strips_an_event_handler_from_a_submission_with_an_attachment(self):
        """A comment handed in alongside a file cannot carry an event handler.

        Attaching a file puts request.FILES on the POST, which is what makes the view build
        SubmissionForm rather than the quick-reply form. Comment text is rendered with |safe
        to the teacher who marks the work, so an `onerror` surviving here runs for them.
        """
        upload = SimpleUploadedFile('notes.txt', b'hello', content_type='text/plain')

        stored, page = self.submit_with_payload(baker.make(Quest, xp=5), {'attachments': upload})

        self.assertNotIn('onerror', stored)
        self.assertIn('<img src="x"', stored)
        self.assertNotIn('onerror="alert(1)"', page)

    def test_complete__strips_an_event_handler_when_the_student_enters_the_xp(self):
        """The same holds on a quest whose XP the student enters.

        That branch builds SubmissionFormCustomXP, which is the other form the view can
        choose, and it inherits the sanitizing now that SubmissionForm does it.
        """
        quest = baker.make(Quest, xp=5, xp_can_be_entered_by_students=True, max_xp=10)

        stored, page = self.submit_with_payload(quest, {'xp_requested': 5})

        self.assertNotIn('onerror', stored)
        self.assertIn('<img src="x"', stored)
        self.assertNotIn('onerror="alert(1)"', page)

    def test_complete__keeps_the_formatting_a_comment_is_allowed(self):
        """Sanitizing must not cost the rich formatting the editor is there to provide."""
        submission = baker.make(QuestSubmission, user=self.test_student, quest=baker.make(Quest, xp=5),
                                semester=self.semester, draft_comment=baker.make(Comment, text='draft'))
        upload = SimpleUploadedFile('notes.txt', b'hello', content_type='text/plain')
        self.client.force_login(self.test_student)

        self.client.post(
            reverse('quests:complete', args=[submission.id]),
            data={'complete': True, 'comment_text': '<b>bold</b> and <i>italic</i>', 'attachments': upload},
            follow=True,
        )

        stored = Comment.objects.order_by('-id').first()
        self.assertIn('<b>bold</b>', stored.text)
        self.assertIn('<i>italic</i>', stored.text)

    def test_complete__auto_approved_message_signs_off_on_its_own_line(self):
        """Handing in an auto-approved quest signs off with a line break, not a literal <br>.

        Messages are escaped unless they are built safely (#2498), and this one carries a break
        and the deck AI's name, so it has to be built with format_html or the student reads the
        tag as text.
        """
        quest = baker.make(Quest, xp=5, verification_required=False)
        submission = baker.make(QuestSubmission, user=self.test_student, quest=quest,
                                draft_comment=baker.make(Comment, text='draft'), semester=self.semester)

        response = self.client.post(
            reverse('quests:complete', args=[submission.id]),
            data={'complete': True, 'comment_text': 'done'},
            follow=True,
        )

        self.assertContains(response, 'Try refreshing your browser in a few moments.')
        self.assertContains(response, 'Thanks! <br>')
        self.assertNotContains(response, '&lt;br&gt;')
        # The deck AI is a User, so its name reaches the page as an escaped format_html argument.
        self.assertContains(response, str(SiteConfig.get().deck_ai))

    def test_complete__records_the_course_the_student_chose(self):
        """Handing in a quest with a course selected files the submission against that course's
        registration, so the XP counts toward it rather than being shared across their courses
        (issue #2440)."""
        maths, _art = (
            baker.make('courses.CourseStudent', user=self.test_student, course=baker.make('courses.Course', title=title),
                       block=baker.make('courses.Block'), semester=self.semester)
            for title in ('Maths', 'Art')
        )
        submission = baker.make(QuestSubmission, user=self.test_student, quest=baker.make(Quest, xp=5),
                                draft_comment=baker.make(Comment, text='draft'), semester=self.semester)

        response = self.client.post(
            reverse('quests:complete', args=[submission.id]),
            data={'complete': True, 'comment_text': 'done', 'registration': maths.pk},
        )

        self.assertEqual(response.status_code, 302)
        submission.refresh_from_db()
        self.assertEqual(submission.registration, maths)

    def test_complete__lets_a_redo_go_back_to_splitting_evenly(self):
        """A submission a teacher returned keeps the course it was handed in against, so redoing
        it with "split evenly" selected has to be able to clear that course again rather than
        leaving the old choice in place (issue #2440)."""
        maths, _art = (
            baker.make('courses.CourseStudent', user=self.test_student, course=baker.make('courses.Course', title=title),
                       block=baker.make('courses.Block'), semester=self.semester)
            for title in ('Maths', 'Art')
        )
        submission = baker.make(QuestSubmission, user=self.test_student, quest=baker.make(Quest, xp=5),
                                draft_comment=baker.make(Comment, text='draft'), semester=self.semester,
                                registration=maths)

        # the empty value is what the "Split evenly between my courses" choice posts
        self.client.post(
            reverse('quests:complete', args=[submission.id]),
            data={'complete': True, 'comment_text': 'redone', 'registration': ''},
        )

        submission.refresh_from_db()
        self.assertIsNone(submission.registration)

    def test_submission__shows_the_course_the_submission_already_counts_toward(self):
        """The picker starts on the submission's own course, so a student coming back to the page
        sees what they chose rather than a form offering to reset it."""
        maths, _art = (
            baker.make('courses.CourseStudent', user=self.test_student, course=baker.make('courses.Course', title=title),
                       block=baker.make('courses.Block'), semester=self.semester)
            for title in ('Maths', 'Art')
        )
        submission = baker.make(QuestSubmission, user=self.test_student, quest=baker.make(Quest, xp=5),
                                draft_comment=baker.make(Comment, text='draft'), semester=self.semester,
                                registration=maths)

        response = self.client.get(reverse('quests:submission', args=[submission.id]))

        # a bound field's value is the raw pk the widget renders as selected
        self.assertEqual(response.context['submission_form']['registration'].value(), maths.pk)

    def test_complete__leaves_the_course_unset_when_the_student_was_not_asked(self):
        """A student in a single course is never asked, so their submission stays unassigned and
        its XP is shared, which for one course is the whole of it."""
        baker.make('courses.CourseStudent', user=self.test_student, course=baker.make('courses.Course'),
                   block=baker.make('courses.Block'), semester=self.semester)
        submission = baker.make(QuestSubmission, user=self.test_student, quest=baker.make(Quest, xp=5),
                                draft_comment=baker.make(Comment, text='draft'), semester=self.semester)

        response = self.client.post(
            reverse('quests:complete', args=[submission.id]),
            data={'complete': True, 'comment_text': 'done'},
        )

        self.assertEqual(response.status_code, 302)
        submission.refresh_from_db()
        self.assertIsNone(submission.registration)

    def test_complete__another_student_cannot_complete_someone_elses_submission(self):
        """A student POSTing complete for another student's submission 404s and changes nothing (#2167).

        Completing publishes the submission's comment and question answers as the owner and marks
        their quest done, so a forged POST would otherwise let one student submit work in another
        student's name.
        """
        other_student = User.objects.create_user('other_student')
        self.client.force_login(other_student)

        response = self.client.post(
            reverse('quests:complete', args=[self.sub.id]),
            data={'complete': True, 'comment_text': "not my submission"},
        )

        self.assertEqual(response.status_code, 404)
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.is_completed)
        self.assertEqual(self.sub.draft_comment.text, "test draft comment")

    def test_complete__staff_can_complete_another_users_submission(self):
        """Staff are not blocked by the ownership guard, matching submission() and drop() (#2167)."""
        self.client.force_login(self.test_teacher)

        with patch('profile_manager.models.Profile.current_teachers', return_value=[self.test_teacher]):
            response = self.client.post(
                reverse('quests:complete', args=[self.sub.id]),
                data={'complete': True, 'comment_text': "marked on the student's behalf"},
            )

        self.assertNotEqual(response.status_code, 404)
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_completed)

    def test_complete__no_comment_and_not_completed_returns_404(self):
        """POSTing complete for an in-progress submission with no draft comment 404s.

        Without a completion or a draft comment the request did not come from the
        submission view, so complete() rejects it.
        """
        # a distinct quest so this in-progress sub doesn't collide with cls.sub
        # (only one in-progress submission per quest/semester is allowed, #1345)
        sub = baker.make(QuestSubmission, user=self.test_student, quest=baker.make(Quest, xp=5),
                         semester=self.semester, is_completed=False)
        self.assertIsNone(sub.draft_comment)
        response = self.client.post(reverse('quests:complete', args=[sub.id]), data={'complete': True})
        self.assertEqual(response.status_code, 404)

    def submitted_comment_text(self, sub, comment_text):
        """Submit a quest with this comment text and return the comment as it was stored.

        Args:
            sub: the in-progress submission to complete, with its draft comment set.
            comment_text: what the student typed into the comment box.

        Returns:
            str: the published comment's HTML, as a teacher would be served it.
        """
        with patch('profile_manager.models.Profile.current_teachers', return_value=[]):
            self.client.post(
                reverse('quests:complete', args=[sub.id]),
                data={'complete': True, 'comment_text': comment_text},
            )
        sub.refresh_from_db()
        return sub.get_comments().first().text

    def test_complete__links_in_a_submitted_comment_open_in_a_new_tab(self):
        """A link a student puts in their submission comment is stored with target="_blank", so
        the teacher reading it keeps the submission page they are marking from (#2711).

        Every other comment on the site gets this from Comment.objects.create_comment(), which
        runs clean_html(); the submission path writes its draft comment directly and has to run
        the same cleanup itself.
        """
        sub = self.draft_submission()

        text = self.submitted_comment_text(sub, '<p>See <a href="https://example.com/docs">my docs</a></p>')

        self.assertIn('<a href="https://example.com/docs" target="_blank">', text)

    def test_complete__a_url_typed_into_a_submitted_comment_becomes_a_link(self):
        """A student who types a URL out rather than using the editor's link button still gets a
        link, and one that opens in a new tab. Left as plain text the teacher cannot click it at
        all, which no amount of client-side patching can fix (#2711)."""
        sub = self.draft_submission()

        text = self.submitted_comment_text(sub, '<p>my work is at https://example.org/bare</p>')

        self.assertIn('href="https://example.org/bare"', text)
        self.assertIn('target="_blank"', text)

    def test_complete__cleans_the_comment_the_same_way_with_and_without_a_draft(self):
        """The view's two branches have to agree. Completing a quest writes the comment straight
        onto the draft; commenting on an already-completed one has no draft left, so it goes
        through create_comment() instead. The same typing must not survive differently (#2711).
        """
        typed = '<p>a link https://example.org/bare</p>'

        with_draft = self.submitted_comment_text(self.draft_submission(), typed)

        # the quick-reply case: completed, and mark_completed() has cleared the draft comment
        commented_on = self.draft_submission()
        commented_on.is_completed = True
        commented_on.draft_comment = None
        commented_on.save()
        self.client.post(
            reverse('quests:complete', args=[commented_on.id]),
            data={'comment': True, 'comment_text': typed},
        )
        without_draft = commented_on.get_comments().first().text

        self.assertIn('target="_blank"', without_draft)
        self.assertEqual(with_draft, without_draft)

    def test_complete__strips_script_from_a_submitted_comment(self):
        """clean_html() also drops <script>, so restoring it closes the same gap for the marking
        page, where the comment is rendered with |safe."""
        sub = self.draft_submission()

        text = self.submitted_comment_text(sub, '<p>hi</p><script>alert(1)</script>')

        self.assertNotIn('<script>', text)

    def draft_submission(self):
        """Return a fresh in-progress submission, on a quest of its own so two of them never
        collide on the one-in-progress-per-quest-per-semester constraint (#1345).

        Returns:
            QuestSubmission: ready for the logged-in student to complete, with a draft comment.
        """
        sub = baker.make(QuestSubmission, user=self.test_student, quest=baker.make(Quest, xp=5),
                         semester=self.semester, is_completed=False)
        sub.draft_comment = Comment.objects.create_comment(
            user=self.test_student, path=sub.get_absolute_url(), text="", target=None)
        sub.save()
        return sub

    def custom_xp_submission(self):
        """Return a fresh in-progress submission (with its draft comment) of a quest whose XP the
        student enters: POSTing it without an XP value is the simplest way to fail form validation."""
        quest = baker.make(Quest, xp=5, xp_can_be_entered_by_students=True)
        sub = baker.make(QuestSubmission, user=self.test_student, quest=quest, semester=self.semester)
        sub.draft_comment = Comment.objects.create_comment(
            user=self.test_student, path=sub.get_absolute_url(), text="", target=None)
        sub.save()
        return sub

    def test_complete__attached_file_survives_a_failed_submit(self):
        """A file attached alongside a missing XP value is kept, not silently dropped (#2427).

        Browsers never repopulate a file input, so without saving the upload the student's file
        vanishes on the re-render with nothing to say so, and they submit again believing the
        file went with it.
        """
        sub = self.custom_xp_submission()
        upload = SimpleUploadedFile("my-work.png", b"file_content", content_type="image/png")

        # no xp_requested, which the custom-XP form requires, so the page re-renders with errors
        response = self.client.post(
            reverse('quests:complete', args=[sub.id]),
            data={'complete': True, 'comment_text': "<p>my work is attached</p>", 'attachments': upload},
        )

        self.assertEqual(response.status_code, 200)
        sub.refresh_from_db()
        documents = list(sub.draft_comment.document_set.all())
        self.assertEqual(len(documents), 1, "the attachment was dropped on re-render")
        self.assertIn("my-work", documents[0].docfile.name)
        # the re-rendered page lists it, so the student can see it was kept
        self.assertContains(response, "my-work")
        self.assertIn(
            "Your attached file was saved, so you don't need to choose it again. "
            "Fix the problems below and submit the quest again.",
            [str(message) for message in get_messages(response.wsgi_request)],
        )

    def test_complete__a_failed_submit_keeps_the_past_work_panel(self):
        """The page re-rendered with a failed submit's errors still shows the student their
        teacher's reply in the "Past Submissions and Replies" panel (#2970)."""
        sub = self.custom_xp_submission()
        Comment.objects.create_comment(
            user=self.test_teacher, path=sub.get_absolute_url(), text="Try a longer password", target=sub,
        )

        # no xp_requested, which the custom-XP form requires, so the page re-renders with errors
        response = self.client.post(
            reverse('quests:complete', args=[sub.id]), data={'complete': True, 'comment_text': "<p>done</p>"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Past Submissions and Replies')
        self.assertContains(response, "Try a longer password")

    def test_complete__several_attached_files_survive_a_failed_submit(self):
        """Every attachment is kept, and the notice reads for more than one file (#2427)."""
        sub = self.custom_xp_submission()
        uploads = [
            SimpleUploadedFile("first-file.png", b"file_content", content_type="image/png"),
            SimpleUploadedFile("second-file.png", b"file_content", content_type="image/png"),
        ]

        response = self.client.post(
            reverse('quests:complete', args=[sub.id]),
            data={'complete': True, 'comment_text': "<p>both attached</p>", 'attachments': uploads},
        )

        sub.refresh_from_db()
        self.assertEqual(sub.draft_comment.document_set.count(), 2)
        self.assertContains(response, "first-file")
        self.assertContains(response, "second-file")
        self.assertIn(
            "Your attached files were saved, so you don't need to choose them again. "
            "Fix the problems below and submit the quest again.",
            [str(message) for message in get_messages(response.wsgi_request)],
        )

    def test_complete__kept_attachment_publishes_with_the_comment_on_the_retry(self):
        """The file kept from a failed submit publishes with the comment when the student submits
        again, without re-choosing it and without it being attached twice (#2427).

        The second attempt only fixes the XP, leaving the file input empty as browsers force the
        student to; that must neither lose the kept file nor duplicate it.
        """
        sub = self.custom_xp_submission()
        url = reverse('quests:complete', args=[sub.id])
        upload = SimpleUploadedFile("my-work.png", b"file_content", content_type="image/png")

        self.client.post(url, data={'complete': True, 'comment_text': "<p>attached</p>", 'attachments': upload})
        sub.refresh_from_db()
        kept_comment = sub.draft_comment

        with patch('profile_manager.models.Profile.current_teachers', return_value=[self.test_teacher]):
            self.client.post(url, data={'complete': True, 'comment_text': "<p>attached</p>", 'xp_requested': 5})

        sub.refresh_from_db()
        self.assertTrue(sub.is_completed)
        self.assertEqual(kept_comment.document_set.count(), 1)
        self.assertIn(kept_comment, sub.get_comments())

    def test_skip__student_not_earning_xp_transfers_their_own_submission(self):
        """A student who is not earning XP can skip their own submission: it is approved as a transfer.

        Transfer students carry their marks in from elsewhere, so the quest has to end up approved
        (it counts as done, and unlocks whatever it is a prerequisite for) while granting no XP.
        """
        profile = self.test_student.profile
        profile.not_earning_xp = True
        profile.save()

        response = self.client.post(reverse('quests:skip', args=[self.sub.id]))

        self.assertRedirects(response, reverse('quests:quests'), fetch_redirect_response=False)
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_completed)
        self.assertTrue(self.sub.is_approved)
        self.assertTrue(self.sub.do_not_grant_xp)
        self.assertSuccessMessage(response)

    def post_complete(self, button='complete', submission_comment="test comment", teachers_list=None):
        """ Convenience method for posting the complete() view.
        If teachers_list is not provided, [self.test_teacher] is used.
        """
        if not teachers_list:
            teachers_list = [self.test_teacher]
        with patch('profile_manager.models.Profile.current_teachers', return_value=teachers_list):
            response = self.client.post(
                reverse('quests:complete', args=[self.sub.id]),
                data={'comment_text': submission_comment, button: True}
            )
        return response

    def test_complete__keeps_the_editors_paragraphs_as_they_are(self):
        """The editor lays a comment out in paragraphs already, so the published comment is that
        markup rather than those paragraphs nested inside another one (#2713)."""
        self.post_complete(submission_comment="<p>Done!</p><p>Second paragraph.</p>")

        published = Comment.objects.all_with_target_object(self.sub).get()
        self.assertEqual(published.text, "<p>Done!</p><p>Second paragraph.</p>")

    def test_complete__puts_a_plain_comment_in_a_paragraph(self):
        """Text with no markup of its own, as the quick reply box posts it, gets its paragraph."""
        self.post_complete(submission_comment="thanks")

        self.assertEqual(Comment.objects.all_with_target_object(self.sub).get().text, "<p>thanks</p>")

    def test_complete__puts_the_placeholder_text_in_a_paragraph(self):
        """The text the view writes for a quest handed in with no comment is a paragraph too."""
        self.sub.quest.verification_required = False
        self.sub.quest.save()

        self.post_complete(submission_comment="<p><br></p>")

        self.assertEqual(
            Comment.objects.all_with_target_object(self.sub).get().text, "<p>(submitted without comment)</p>"
        )

    def test_complete__quick_reply_form(self):
        """ Students can complete quests that are available to them.  Form is submitted with the 'complete' button
        Are redirected to their available quests page, submission is marked completed and has a completion time.
        Tests for file-less submissions are labeled under the quick reply form because of the form selection
        logic in the view being tested, but are still possible from the standard submission form.
        """
        comment = "test submission comment"
        response = self.post_complete(submission_comment=comment)
        self.assertRedirects(response, expected_url=reverse('quests:quests'))
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_completed)

        self.assertSuccessMessage(response)

        # make sure the comment was created
        comments = self.sub.get_comments()
        self.assertEqual(comments.count(), 1)
        self.assertEqual(comments[0].text, f'<p>{comment}</p>')

    def test_complete_quick_reply_form__sanitizes_html(self):
        """HTML entered in the quick reply form is sanitized when the comment is saved:
        scripts and event handlers are stripped so nothing executes when the comment is
        rendered. Regression test for issue #1343.
        """
        payload = '<script>alert("xss")</script><img src=x onerror=alert(1)>'
        response = self.post_complete(submission_comment=payload)
        self.assertRedirects(response, expected_url=reverse('quests:quests'))

        comments = self.sub.get_comments()
        self.assertEqual(comments.count(), 1)
        self.assertNotIn('<script', comments[0].text)
        self.assertIn('&lt;script&gt;', comments[0].text)
        self.assertNotIn('onerror', comments[0].text)

    def test_complete_quick_reply_form__preserves_formatting(self):
        """Legitimate formatting HTML from the submission editor is preserved (not
        escaped) when the comment is saved, so it renders instead of showing its literal
        tags. Regression test for issue #2113.
        """
        response = self.post_complete(submission_comment='<p>giggity <b>bold</b></p>')
        self.assertRedirects(response, expected_url=reverse('quests:quests'))

        comments = self.sub.get_comments()
        self.assertEqual(comments.count(), 1)
        # the formatting tags survive as real HTML, not escaped literal text
        self.assertIn('<b>bold</b>', comments[0].text)
        self.assertNotIn('&lt;b&gt;', comments[0].text)
        self.assertNotIn('&lt;p&gt;', comments[0].text)

    def test_complete__no_verification(self):
        """ Checks if a student completing a submission that causes their XP to go over
        the threshold for 'Digital Novice' rank (60 XP) generates a notification
        """
        # digital novice is 60 xp
        # create quest that can hit that rank with 2 submissions
        self.assertTrue(Rank.objects.filter(name='Digital Novice').exists())
        quest = baker.make(Quest, xp=40, max_repeats=-1, verification_required=False)
        sub_recipe = recipe.Recipe(QuestSubmission, quest=quest, user=self.test_student, is_completed=True, semester=self.semester)

        # confirm theres no false positive with the notification
        # as 40 xp (submission) < 60 xp (rank)
        submission1 = sub_recipe.make()
        response = self.client.post(reverse('quests:complete', args=[submission1.id]), data={'complete': True})
        self.assertEqual(response.status_code, 302)

        # Should be no notifications since no approval and no rank up
        self.assertEqual(Notification.objects.all_for_user(self.test_student).count(), 0)

        # another completed submission should rank self.test_student up
        # as 80 xp (40 + 40 xp) > 60 xp (rank)
        submission2 = sub_recipe.make()
        response = self.client.post(reverse('quests:complete', args=[submission2.id]), data={'complete': True})
        self.assertEqual(response.status_code, 302)

        # notifications: 1 promoted
        self.assertEqual(Notification.objects.all_for_user(self.test_student).count(), 1)

        # assert that xp matches rank
        self.test_student.refresh_from_db()
        self.assertEqual(self.test_student.profile.xp_cached, 80)

    def test_complete__no_verification_and_custom_xp(self):
        """ Checks if a student completing a submission with custom xp that causes their XP to go over
        the threshold for 'Digital Novice' rank (60 XP) generates a notification
        """
        self.assertTrue(Rank.objects.filter(name='Digital Novice').exists())

        # Ensure rank popup will only show if xp_requested is taken into account.
        # if not it wont since standard xp is 40 (40 xp < 60 xp (rank))
        # request xp is 80 (80 xp > 60 xp (rank))
        quest = baker.make(Quest, xp=40, xp_can_be_entered_by_students=True, verification_required=False)
        # complete view doesn't take in xp_request attribute, only as form data
        submission_custom_xp = baker.make(QuestSubmission, quest=quest, user=self.test_student, is_completed=True, semester=self.semester)

        #
        response = self.client.post(reverse('quests:complete', args=[submission_custom_xp.id]), data={'complete': True, 'xp_requested': 80})
        self.assertEqual(response.status_code, 302)

        # notifications: 1 promoted
        self.assertEqual(Notification.objects.all_for_user(self.test_student).count(), 1)

        # assert that xp matches rank
        self.test_student.refresh_from_db()
        self.assertEqual(self.test_student.profile.xp_cached, 80)

    def test_complete__custom_xp_out_of_range_is_a_form_error(self):
        """A requested XP the submission can't store is answered on the form, not with a server error.

        xp_requested is a PositiveIntegerField, so a negative number, or one past 2147483647,
        can't be saved: the form says so beside the field, and the submission isn't handed in.
        """
        quest = baker.make(Quest, xp=40, xp_can_be_entered_by_students=True, verification_required=False)
        submission = baker.make(
            QuestSubmission, quest=quest, user=self.test_student, semester=self.semester,
            draft_comment=baker.make(Comment, text="draft"),
        )

        for out_of_range in (2147483648, -5):
            with self.subTest(xp_requested=out_of_range):
                response = self.client.post(
                    reverse('quests:complete', args=[submission.id]),
                    data={'complete': True, 'xp_requested': out_of_range},
                )

                self.assertEqual(response.status_code, 200)
                self.assertIn('xp_requested', response.context['submission_form'].errors)
                submission.refresh_from_db()
                self.assertFalse(submission.is_completed)
                self.assertEqual(submission.xp_requested, 0)

    def test_complete__xp_requested_when_is_approved(self):
        """ Checks that xp_requested can't be changed after a qubmission is approved
        and also checks the bugfix for https://github.com/bytedeck/bytedeck/issues/1561
        """
        quest = baker.make(Quest, xp_can_be_entered_by_students=True)
        submission = baker.make(
            QuestSubmission,
            quest=quest,
            user=self.test_student,
            is_completed=True,
            is_approved=True,  # this means shouldn't be able to change xp_requested anymore
            xp_requested=10,  # for later comparison to make sure it isn't changed
        )

        self.client.force_login(self.test_student)
        url = reverse("quests:complete", args=[submission.pk])

        response = self.client.post(
            url,
            data={
                "xp_requested": 50,  # should be trigger error
                "comment": "1",
                "comment_text": "just a comment",
            }
        )

        self.assertContains(
            response,
            "already been approved",
            status_code=403,
        )
        submission.refresh_from_db()
        self.assertEqual(submission.xp_requested, 10)  # Ensure XP wasn't updated

    def test_complete__no_comment_when_verification_not_required(self):
        """ When a quest is automatically approved, it does not require a comment
        """
        self.sub.quest.verification_required = False
        self.sub.quest.save()

        response = self.post_complete(submission_comment="")
        self.assertRedirects(response, expected_url=reverse('quests:quests'))
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_completed)

        self.assertSuccessMessage(response)

    def test_complete__no_comment_but_verification_required(self):
        """ When a quest requires teacher's approval, it means they must include either files or a comment
        """
        self.sub.quest.verification_required = True
        self.sub.quest.save()

        response = self.post_complete(submission_comment="")

        # Should redirect back to the submission with error message
        self.assertRedirects(response, expected_url=self.sub.get_absolute_url())
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.is_completed)

        self.assertErrorMessage(response)

    def test_complete__empty_looking_comment_but_verification_required(self):
        """An editor nobody typed in does not satisfy the attach-or-comment rule (#2609).

        The summernote editor never posts an empty string. It posts markup, and markup is
        truthy, so each of these reads as a real comment unless the check asks what the
        markup renders as. On a verification-required quest that means the student completes
        with nothing for the teacher to verify, and the teacher gets a submission whose
        comment renders as blank space.
        """
        self.sub.quest.verification_required = True
        self.sub.quest.save()

        for empty in ("<p><br></p>", "<p></p>", "<p> </p>", "<p>&nbsp;</p>", "<p><br></p><p><br></p>"):
            with self.subTest(comment=empty):
                response = self.post_complete(submission_comment=empty)

                self.assertRedirects(response, expected_url=self.sub.get_absolute_url())
                self.sub.refresh_from_db()
                self.assertFalse(self.sub.is_completed)
                self.assertErrorMessage(response)

    def test_complete__file_already_on_the_draft_satisfies_verification(self):
        """A file stored on the draft counts as something to verify, with no comment (#2756).

        Choosing a file saves the draft at once and stores the file on it (#2749), then
        clears the input the file was chosen in. So by the time the student presses Submit,
        the file they can see in their attachments list is on the draft and is not in the
        request at all. A quest that asks for "a file or a comment" has to accept it.
        """
        self.sub.quest.verification_required = True
        self.sub.quest.save()
        Document.objects.create(comment=self.draft_comment, docfile=ContentFile(b'my work', name='work.txt'))

        response = self.post_complete(submission_comment="")

        self.assertRedirects(response, expected_url=reverse('quests:quests'))
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_completed)

    def test_complete__file_already_on_the_draft_is_published_with_it(self):
        """The file stored on the draft is on the comment the completion publishes.

        The draft comment is what gets published, so its stored files go with it: the
        teacher approving the quest sees the file the student was shown as attached.
        """
        self.sub.quest.verification_required = True
        self.sub.quest.save()
        document = Document.objects.create(
            comment=self.draft_comment, docfile=ContentFile(b'my work', name='work.txt'),
        )

        self.post_complete(submission_comment="")

        document.refresh_from_db()
        published = Comment.objects.all_with_target_object(self.sub)
        self.assertIn(document.comment, published)

    def test_complete__locks_the_submission_before_it_reads_the_drafts_files(self):
        """The submission row is locked before the draft's files are counted, and only that row.

        What the student has attached is read from the draft and then published from it later
        in the same request, while the student can delete a draft file at the same moment. The
        delete endpoint takes this row's lock, so taking it here first is what keeps the files
        checked and the files published the same ones.

        The lock names the submission alone (FOR UPDATE OF): the query joins the quest, and
        locking that row too would queue every student completing the same quest behind one
        another.
        """
        self.sub.quest.verification_required = True
        self.sub.quest.save()
        Document.objects.create(comment=self.draft_comment, docfile=ContentFile(b'my work', name='work.txt'))

        with CaptureQueriesContext(connection) as queries:
            self.post_complete(submission_comment="")

        statements = [query['sql'] for query in queries]
        locks = [index for index, sql in enumerate(statements) if 'FOR UPDATE' in sql]
        reads_of_files = [index for index, sql in enumerate(statements) if 'FROM "comments_document"' in sql]

        self.assertEqual(len(locks), 1, 'the submission is locked exactly once')
        self.assertIn('FOR UPDATE OF "quest_manager_questsubmission"', statements[locks[0]])
        self.assertTrue(reads_of_files, 'the draft files were read')
        self.assertLess(locks[0], reads_of_files[0], 'the lock is taken before the files are read')

    def test_complete__blank_comment_on_a_completed_quest_is_refused_without_a_draft(self):
        """Commenting on a completed quest with nothing to say is refused, and does not crash.

        Completing a quest clears its draft (mark_completed), so the Comment button on a
        completed quest is the one way into this view with no draft at all. Asking the draft
        for its files must not assume there is one, and with no comment and nothing posted
        the student is asked to leave a comment rather than posting an empty one.
        """
        self.sub.is_completed = True
        self.sub.draft_comment = None
        self.sub.save()

        response = self.post_complete(button='comment', submission_comment="")

        self.assertRedirects(response, expected_url=self.sub.get_absolute_url())
        self.assertErrorMessage(response)
        self.assertFalse(Comment.objects.all_with_target_object(self.sub).exists())

    def test_complete__comment_that_is_only_an_image_satisfies_verification(self):
        """A comment made entirely of a pasted image is a real comment and completes.

        Stripping the tags out of it leaves nothing, so an emptiness test judging on text
        alone would bounce a student who answered "show me your work" the way the quest
        invites. Refusing a real comment is worse for them than accepting a blank one.
        """
        self.sub.quest.verification_required = True
        self.sub.quest.save()

        response = self.post_complete(submission_comment='<p><img src="/media/screenshot.png"></p>')

        self.assertRedirects(response, expected_url=reverse('quests:quests'))
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_completed)

    def test_quest_not_available__unpublished(self):
        """ If a quest is unpublished (moved to drafts) while a student's submission is
        in progress, they should not be able to complete it by entering the completion
        url directly. Regression test for issue #535.
        """
        self.quest.published = False
        self.quest.save()

        response = self.post_complete()
        self.assertEqual(response.status_code, 404)
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.is_completed)

    def test_quest_not_available__archived(self):
        """ If a quest is archived while a student's submission is in progress, they
        should not be able to complete it by entering the completion url directly.
        Regression test for issue #535.
        """
        self.quest.archived = True
        self.quest.save()

        response = self.post_complete()
        self.assertEqual(response.status_code, 404)
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.is_completed)

    def test_quest_not_available__staff_also_404(self):
        """ Staff also can't complete submissions of unpublished quests: the default
        QuestSubmission queryset excludes unpublished/archived quests for everyone,
        so the view's get_object_or_404 lookup fails.
        """
        self.client.force_login(self.test_teacher)
        self.quest.published = False
        self.quest.save()
        draft_comment = baker.make(Comment, text="test draft comment")
        staff_sub = baker.make(QuestSubmission, user=self.test_teacher, quest=self.quest,
                               draft_comment=draft_comment, semester=self.semester)

        with patch('profile_manager.models.Profile.current_teachers', return_value=[self.test_teacher]):
            response = self.client.post(
                reverse('quests:complete', args=[staff_sub.id]),
                data={'comment_text': "test comment", 'complete': True}
            )
        self.assertEqual(response.status_code, 404)
        staff_sub.refresh_from_db()
        self.assertFalse(staff_sub.is_completed)

    def test_complete__no_notification_for_own_teacher(self):
        """ Teacher should NOT be notified when their student complete's a quest, because it
        will appear in there approvals tab anyway, so redundant
        """
        self.sub.quest.verification_required = True  # default anyway, but make it explicit
        self.sub.quest.save()

        self.post_complete()

        notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
        self.assertEqual(notifications.count(), 0)

    def test_complete__notifies_teacher_on_comment_when_no_verification(self):
        """ Teacher SHOULD be notified when their student complete's a quest if:
        1. it has a comment, AND
        2. it does not require verification
        Otherwise teacher would not notice the comment
        """
        self.sub.quest.verification_required = False
        self.sub.quest.save()

        self.post_complete()

        notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
        self.assertEqual(notifications.count(), 1)

    def test_complete__no_notification_when_no_comment_and_no_verification(self):
        """ Teacher should NOT be notified when there is no comment and it's auto-approved (verification_required=False):
        """
        self.sub.quest.verification_required = False
        self.sub.quest.save()

        self.post_complete(submission_comment="")

        notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
        self.assertEqual(notifications.count(), 0)

    def test_complete__no_notification_for_an_empty_looking_comment(self):
        """No teacher notification for a comment box the student typed nothing into (#2609).

        On an auto-approved quest a comment is the only reason to notify a teacher, since the
        quest never reaches the approvals tab. The editor posts markup rather than an empty
        string, so each of these looked like a comment and sent the teacher to read one that
        renders as blank space. Every payload here got through, the exact `<p><br></p>`
        included: the POST path builds SubmissionQuickReplyFormStudent, whose comment_text is
        a plain Textarea, so summernote's own empty-string handling never runs.
        """
        self.sub.quest.verification_required = False
        self.sub.quest.save()

        for empty in ("<p><br></p>", "<p></p>", "<p> </p>", "<p>&nbsp;</p>", "<p><br></p><p><br></p>"):
            with self.subTest(comment=empty):
                Notification.objects.all().delete()
                self.post_complete(submission_comment=empty)

                notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
                self.assertEqual(notifications.count(), 0)

    def test_complete__specific_teacher_is_own_teacher_no_notification(self):
        """
        If a quest has a specific teacher set to notify and that teacher is also the student's current teacher,
        then no notification should be sent, because the submission will already appear in their "Approvals" tab.
        """
        self.sub.quest.specific_teacher_to_notify = self.test_teacher
        self.sub.quest.save()

        self.post_complete(teachers_list=[self.test_teacher])  # test_teacher is default but be explicit

        notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
        self.assertEqual(notifications.count(), 0)

    def test_complete__specific_teacher_is_other_teacher_no_notification(self):
        """
        If a quest has a specific teacher set to notify who is not the student's current teacher,
        the submission should appear in that teacher's "Approvals" tab, and no notification should be sent
        since it's already visible there.
        Likewise no notification should be sent to the student's current teacher.
        """
        special_teacher = User.objects.create_user('special_teacher', is_staff=True)
        self.sub.quest.specific_teacher_to_notify = special_teacher
        self.sub.quest.save()

        self.post_complete(teachers_list=[self.test_teacher])  # test_teacher is default but be explicit

        # asserts that the quest is in the specific_teacher_to_notify "Approvals" tab
        self.assertIn(self.sub, QuestSubmission.objects.all_awaiting_approval(teacher=special_teacher))

        # Shouldn't notify the specific other teacher since it should show up in their "Approvals" tab
        notifications = Notification.objects.all_for_user_target(special_teacher, self.sub)
        self.assertEqual(notifications.count(), 0)

        # and still no notification needed for actual teacher of student:
        notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
        self.assertEqual(notifications.count(), 0)

    def test_comment__on_completed_quest(self):
        """ Students can comment on already completed quests.
        """
        comment = "test submission comment"
        response = self.post_complete(button="comment", submission_comment=comment)
        self.assertRedirects(response, expected_url=reverse('quests:quests'))

        self.assertSuccessMessage(response)
        # make sure the comment was created
        comments = self.sub.get_comments()
        self.assertEqual(comments.count(), 1)
        self.assertEqual(comments[0].text, f'<p>{comment}</p>')

    def test_comment__no_comment_verification_not_required(self):
        """ When commenting on an already completed quest, needs to actually comment with something
        whether or not verification was required originally
        """
        self.sub.quest.verification_required = False
        self.sub.quest.save()

        response = self.post_complete(button="comment", submission_comment="")
        # Should redirect back to the submission with error message
        self.assertRedirects(response, expected_url=self.sub.get_absolute_url())
        self.assertErrorMessage(response)

    def test_comment__no_comment_but_verification_required(self):
        """ When commenting on an already completed quest, needs to actually comment with something
        whether or not verification was required originally
        """
        self.sub.quest.verification_required = True
        self.sub.quest.save()

        response = self.post_complete(button="comment", submission_comment="")

        # Should redirect back to the submission with error message
        self.assertRedirects(response, expected_url=self.sub.get_absolute_url())
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.is_completed)

        self.assertErrorMessage(response)

    def test_comment__notifies_own_teacher(self):
        """ Teacher should be notified when their student comments on an already complete's a quest
        """
        self.sub.quest.verification_required = True  # default anyway, but make it explicit
        self.sub.quest.save()

        self.post_complete(button="comment")
        notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
        self.assertEqual(notifications.count(), 1)

    def test_comment_button__notifications_comment_when_verification_not_required(self):
        """ Teacher SHOULD always be notified on comments on already completed quests,
        even if verification was not required originally
        """
        self.sub.quest.verification_required = False
        self.sub.quest.save()

        self.post_complete(button="comment")

        notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
        self.assertEqual(notifications.count(), 1)

    def test_comment__specific_teacher_is_own_teacher_notifies_once(self):
        """ If comment is left on an already completed quest that has a specific teacher linked to it,
        both of them should be notified of the comment (the specific teacher, and the normal teacher)

        In this case, they are the same teacher, so don't send two notifications!
        """
        self.sub.quest.specific_teacher_to_notify = self.test_teacher
        self.sub.quest.save()

        self.post_complete(button="comment", teachers_list=[self.test_teacher])  # test_teacher is default but be explicit

        notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
        self.assertEqual(notifications.count(), 1)

    def test_comment__specific_teacher_is_other_teacher_notifies_both(self):
        """ If comment is left on an already completed quest that has a specific teacher linked to it,
        both of them should be notified of the comment (the specific teacher, and the normal teacher)
        """
        special_teacher = User.objects.create_user('special_teacher', is_staff=True)
        self.sub.quest.specific_teacher_to_notify = special_teacher
        self.sub.quest.save()

        self.post_complete(button="comment", teachers_list=[self.test_teacher])  # test_teacher is default but be explicit

        notifications = Notification.objects.all_for_user_target(special_teacher, self.sub)
        self.assertEqual(notifications.count(), 1)

        # and notify actual teacher of student:
        notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
        self.assertEqual(notifications.count(), 1)

    def test_comment__teacher_comment_notifies_student(self):
        """ When a teacher comments on submission and student gets notified
        """
        # log in a teacher to comment on the submission
        self.client.force_login(self.test_teacher)
        self.post_complete(button="comment")

        # Teacher shouldn't get a nofication if they are the ones leaving a comment
        notifications = Notification.objects.all_for_user_target(self.test_teacher, self.sub)
        self.assertEqual(notifications.count(), 0)

        # Student is notified
        notifications = Notification.objects.all_for_user_target(self.test_student, self.sub)
        self.assertEqual(notifications.count(), 1)

    def test_comment__files_attached_in_form(self):
        """ Files can be uploaded and attached to comments when completing or commenting on quests
        and a link to the file is included in the comment.
        """
        test_files = create_two_test_files()
        with patch('profile_manager.models.Profile.current_teachers', return_value=[self.test_teacher]):
            response = self.client.post(
                reverse('quests:complete', args=[self.sub.id]),
                data={'comment': True, 'attachments': test_files}
            )

        self.assertRedirects(response, expected_url=reverse('quests:quests'))

        # make sure the files exist
        from comments.models import Comment
        comment = Comment.objects.all_with_target_object(self.sub).first()
        self.assertTrue(comment)  # not empty or None etc
        # in the order they were attached: Document has no default ordering, so without one the
        # database may hand the two back either way round
        comment_files_qs = comment.document_set.order_by('pk')
        self.assertEqual(comment_files_qs.count(), 2)

        # make sure they are the correct
        comment_files = list(comment_files_qs)  # evalute qs so we can slice without weirdness
        import os
        self.assertEqual(os.path.basename(comment_files[0].docfile.name), test_files[0].name)
        self.assertEqual(os.path.basename(comment_files[1].docfile.name), test_files[1].name)

    def test_comment__multiple_comments_from_user(self):
        """ Tests the functionality of comments made by user using standard and quick reply forms.
        """
        # complete quest as the only way user can comment is if they complete
        self.post_complete(button='complete', submission_comment='submitted')

        # comments using submission
        self.assert200('quests:submission', args=[self.sub.id])  # simulate user going to submission to comment
        self.post_complete(button='comment', submission_comment='comment from submission #1')
        self.sub.refresh_from_db()
        self.assertIsNone(self.sub.draft_comment)
        self.assertTrue(Comment.objects.filter(text__contains='comment from submission #1').exists())

        self.assert200('quests:submission', args=[self.sub.id])  # simulate user going to submission to comment
        self.post_complete(button='comment', submission_comment='comment from submission #2')
        self.sub.refresh_from_db()
        self.assertIsNone(self.sub.draft_comment)
        self.assertTrue(Comment.objects.filter(text__contains='comment from submission #2').exists())

        # comments using quick reply
        self.post_complete(button='comment', submission_comment='comment from quick reply #1')
        self.sub.refresh_from_db()
        self.assertIsNone(self.sub.draft_comment)
        self.assertTrue(Comment.objects.filter(text__contains='comment from quick reply #1').exists())

    def test_complete__unrecognized_submit_button_returns_404(self):
        """ Unrecognized form submit button should 404.
        In some views Summernote was causing problems by submitting the form via ajax """
        response = self.post_complete(button="non_existant_button")
        self.assertEqual(response.status_code, 404)


class QuestBulkEditViewTests(ByteDeckTenantTestCase):
    @classmethod
    def setUpTestData(cls):
        """Create a teacher and an unpublished and a published quest shared across the tests."""
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)

        cls.url = reverse("quests:bulk_edit_quests")
        # create test quests here
        cls.quest1 = baker.make(Quest, published=False)
        cls.quest2 = baker.make(Quest, published=True)

    def setUp(self):
        """Set up a tenant-aware test client and log in the teacher."""
        self.client.force_login(self.test_teacher)

    def test_bulk_edit__get_renders_with_bulk_edit_mode(self):
        """A staff GET with ?bulk_edit renders the available-quests tab in bulk-edit mode."""
        response = self.client.get(self.url, {'bulk_edit': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['bulk_edit_mode'])

    def test_bulk_update_quests__saves_extra_update_fields(self):
        """bulk_update_quests threads extra_update_fields into each quest's save(update_fields=...).

        The method only mutates the field_updates keys, so extra_update_fields has no
        observable persistence side-effect on its own; asserting it lands in update_fields
        is what makes the test fail if that handling is removed.
        """
        from quest_manager.views import QuestBulkEditView

        quests = Quest.objects.filter(id__in=[self.quest1.id, self.quest2.id])
        with patch.object(Quest, 'save', autospec=True) as mock_save:
            count = QuestBulkEditView.bulk_update_quests(
                quests,
                field_updates={'published': True},
                extra_update_fields=['xp'],
            )
        self.assertEqual(count, 2)
        self.assertEqual(mock_save.call_count, 2)
        for call in mock_save.call_args_list:
            self.assertIn('published', call.kwargs['update_fields'])  # the field_updates key
            self.assertIn('xp', call.kwargs['update_fields'])  # the extra_update_fields entry

    def test_bulk_edit__redirects_if_no_ids(self):
        """
        Should redirect with a warning if no quest IDs are provided.
        """
        response = self.client.post(self.url, {})
        self.assertEqual(response.status_code, 302)
        messages = [m.message for m in get_messages(response.wsgi_request)]
        self.assertIn("No quests selected.", messages[0])

    def test_bulk_edit__unrecognized_action_redirects_without_change(self):
        """A POST with selected quests but an action matching none of the handled actions
        falls through to a plain redirect: no message and no change to the quests."""
        response = self.client.post(self.url, {
            "selected_quests[]": [self.quest1.id],
            "action": "not_a_real_action",
        })
        self.assertRedirects(response, reverse("quests:quests"), fetch_redirect_response=False)
        # No branch matched, so no success/warning message was queued...
        self.assertEqual([m.message for m in get_messages(response.wsgi_request)], [])
        # ...and the unpublished quest was left untouched.
        self.quest1.refresh_from_db()
        self.assertFalse(self.quest1.published)

    def test_bulk_edit__returns_to_the_tab_it_was_taken_on(self):
        """Publishing from the Drafts tab leaves the teacher on the Drafts tab, in bulk edit mode
        as they were (#2859)."""
        drafts_tab = reverse("quests:drafts") + "?bulk_edit=1"

        response = self.client.post(self.url, {
            "selected_quests[]": [self.quest1.id],
            "action": "publish",
        }, HTTP_REFERER=drafts_tab)

        self.assertRedirects(response, drafts_tab, fetch_redirect_response=False)

    def test_bulk_edit__publishes_unpublished_quests(self):
        """
        Should mark unpublished quests as published and clear the editor.
        """
        response = self.client.post(self.url, {
            "selected_quests[]": [self.quest1.id],
            "action": "publish"
        })
        self.assertEqual(response.status_code, 302)
        self.quest1.refresh_from_db()
        self.assertTrue(self.quest1.published)
        self.assertIsNone(self.quest1.editor)

    def test_bulk_edit__unpublishes_published_quests(self):
        """
        Should set `published=False` for quests that were previously published.
        """
        response = self.client.post(self.url, {
            "selected_quests[]": [self.quest2.id],
            "action": "unpublish"
        })
        self.assertEqual(response.status_code, 302)
        self.quest2.refresh_from_db()
        self.assertFalse(self.quest2.published)

    def test_bulk_edit__deletes_quests(self):
        """
        Should delete the selected quests.
        """
        response = self.client.post(self.url, {
            "selected_quests[]": [self.quest2.id],
            "action": "delete"
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Quest.objects.filter(id=self.quest2.id).exists())

    def test_bulk_edit__unarchives_archived_quests(self):
        """
        Should set `archived=False` for selected archived quests.
        """
        self.quest1.archived = True
        self.quest1.save(update_fields=["archived"])

        response = self.client.post(self.url, {
            "selected_quests[]": [self.quest1.id],
            "action": "unarchive"
        })
        self.assertEqual(response.status_code, 302)
        self.quest1.refresh_from_db()
        self.assertFalse(self.quest1.archived)

    def test_bulk_edit__delete_archived_quest(self):
        """
        Deleting an archived quest should also be allowed (uses all_including_archived()).
        """
        self.quest1.archived = True
        self.quest1.save(update_fields=["archived"])

        response = self.client.post(self.url, {
            "selected_quests[]": [self.quest1.id],
            "action": "delete"
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Quest.objects.filter(id=self.quest1.id).exists())

    def test_bulk_edit__mode_flag_reflects_query_param(self):
        """
        bulk_edit_mode should be True when '?bulk_edit' param is present,
        and False when missing.
        """
        # With param
        url_with_param = reverse("quests:available") + "?bulk_edit"
        response = self.client.get(url_with_param)
        self.assertTrue(response.context["bulk_edit_mode"])

        # Without param
        url_without_param = reverse("quests:available")
        response = self.client.get(url_without_param)
        self.assertFalse(response.context["bulk_edit_mode"])

    def test_bulk_edit_buttons__on_drafts_page(self):
        """
        Drafts bulk edit view should display 'Publish' and 'Delete' buttons,
        but not the 'Unpublish' button.
        """
        url = reverse("quests:drafts") + "?bulk_edit"
        response = self.client.get(url)
        self.assertContains(response, "Publish All Selected")
        self.assertNotContains(response, "Unpublish All Selected")
        self.assertContains(response, "Delete All Selected")

    def test_bulk_edit_buttons__on_available_page(self):
        """
        Available quests bulk edit view should display 'Unpublish' button,
        but not the 'Publish' or 'Delete' buttons.
        """
        url = reverse("quests:available") + "?bulk_edit"
        response = self.client.get(url)
        self.assertNotContains(response, "Publish All Selected")
        self.assertContains(response, "Unpublish All Selected")
        self.assertNotContains(response, "Delete All Selected")

    def test_bulk_edit_buttons__on_archived_page(self):
        """
        Archived quests bulk edit view should display 'Unarchive' and 'Delete'
        buttons.
        """
        url = reverse("quests:archived") + "?bulk_edit"
        response = self.client.get(url)
        self.assertContains(response, "Unarchive All Selected")
        self.assertContains(response, "Delete All Selected")


class QuestUserStatusViewTests(ByteDeckTenantTestCase):

    @classmethod
    def setUpTestData(cls):
        """Create a staff user, a quest, and three enrolled students shared across the tests."""
        # staff user to login as
        cls.staff_user = baker.make(User, username='staff', is_staff=True)

        # create a quest
        cls.quest = baker.make(Quest, name="Test Quest")

        # create 3 student users (Profiles auto-created by signal)
        cls.students = baker.make(User, _quantity=3, username=baker.seq("student"))
        cls.student1, cls.student2, cls.student3 = cls.students

        for u in cls.students:
            baker.make('courses.CourseStudent', user=u, semester=SiteConfig.get().active_semester)

    def setUp(self):
        """Set up a tenant-aware test client and log in the staff user."""
        self.client.force_login(self.staff_user)

    def test_quest_user_status__marks_an_unpublished_campaign(self):
        """The quest's summary on its user status page marks an unpublished campaign, as the
        quest's own page does (#2965)."""
        self.quest.campaign = baker.make(Category, title="Draft Campaign", published=False)
        self.quest.save()
        response = self.client.get(reverse('quests:quest_user_status', args=[self.quest.id]))
        self.assertContains(response, "Draft Campaign (unpublished)</a>")

    def test_quest_user_status__displays_users_and_statuses(self):
        """
        Verify that the quest_user_status view:
        - Lists all relevant users with the correct status label
        (Approved, Returned, Awaiting Approval, and optionally Not Started).
        - Provides accurate counts and percentages in status_stats.
        - Correctly maps:
            * Approved submissions -> Approved
            * Returned submissions -> Returned
            * Submitted but not approved submissions -> Awaiting Approval
        """
        # Approved submission
        QuestSubmission.objects.create(
            quest=self.quest,
            user=self.student1,
            is_approved=True,
            is_completed=True,
            time_approved=timezone.now(),
            time_completed=timezone.now(),
            ordinal=1,
            semester=SiteConfig.get().active_semester,
        )

        # Returned submission
        QuestSubmission.objects.create(
            quest=self.quest,
            user=self.student2,
            is_approved=False,
            is_completed=False,
            time_returned=timezone.now(),
            time_completed=timezone.now(),
            ordinal=1,
            semester=SiteConfig.get().active_semester,
        )

        # Pending submission
        QuestSubmission.objects.create(
            quest=self.quest,
            user=self.student3,
            is_approved=False,
            is_completed=True,
            time_completed=timezone.now(),
            ordinal=1,
            semester=SiteConfig.get().active_semester,
        )

        url = reverse('quests:quest_user_status', args=[self.quest.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        # Verify user_status_list
        user_status_list = response.context['user_status_list']
        self.assertEqual(len(user_status_list), 3)
        usernames = [entry['user'].username for entry in user_status_list]
        self.assertIn(self.student1.username, usernames)
        self.assertIn(self.student2.username, usernames)
        self.assertIn(self.student3.username, usernames)

        statuses = {entry['user'].username: entry['status'] for entry in user_status_list}
        self.assertEqual(statuses[self.student1.username], 'Approved')
        self.assertEqual(statuses[self.student2.username], 'Returned')
        self.assertEqual(statuses[self.student3.username], 'Awaiting Approval')

        # Verify the status breakdown (all three students are active and current, none in a block
        # this teacher teaches, so the counts land in the current/active columns).
        breakdown = {row['status']: row for row in response.context['status_breakdown']}
        for group in ('current', 'active'):
            self.assertEqual(breakdown['Approved'][group]['count'], 1)
            self.assertEqual(breakdown['Returned'][group]['count'], 1)
            self.assertEqual(breakdown['Awaiting Approval'][group]['count'], 1)
            self.assertEqual(breakdown['Approved'][group]['percent'], "33%")
            self.assertEqual(breakdown['Returned'][group]['percent'], "33%")
            self.assertEqual(breakdown['Awaiting Approval'][group]['percent'], "33%")

    def test_quest_user_status__lists_named_as_on_the_students_page(self):
        """The page's three lists of students carry the Students page's names, Yours, Current
        and All, with the same descriptions as their hover text (#2136)."""
        response = self.client.get(reverse('quests:quest_user_status', args=[self.quest.id]))

        for scope, name, description in (
            ('my_blocks', 'Yours', 'in a group you are assigned to as the teacher'),
            ('current', 'Current', 'All students registered in a course in an open semester'),
            ('active', 'All', 'All non-archived students'),
        ):
            with self.subTest(name):
                self.assertRegex(
                    response.content.decode(),
                    rf'href="\?scope={scope}" role="button" title="[^"]*{re.escape(description)}[^"]*" class="[^"]*">{name}</a>',
                )
        self.assertNotContains(response, 'My blocks')

    def test_quest_user_status__users_with_no_submission_show_not_started(self):
        """Students without a submission are listed with the 'Not Started' status and no submission."""
        url = reverse('quests:quest_user_status', args=[self.quest.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        user_status_list = response.context['user_status_list']
        self.assertEqual(len(user_status_list), 3)
        for entry in user_status_list:
            self.assertEqual(entry['status'], 'Not Started')
            self.assertIsNone(entry['submission'])

    def test_quest_user_status__latest_attempt_used_when_multiple_submissions_exist(self):
        """
        If a student has an older approved submission and then makes a new attempt
        (awaiting approval), the status should reflect the newest attempt.
        """
        # Student1: older approved
        QuestSubmission.objects.create(
            quest=self.quest,
            user=self.student1,
            is_approved=True,
            is_completed=True,
            time_approved=timezone.now(),
            time_completed=timezone.now(),
            ordinal=1,
            semester=SiteConfig.get().active_semester,
        )
        # Newer pending attempt (creation happens after the above)
        QuestSubmission.objects.create(
            quest=self.quest,
            user=self.student1,
            is_approved=False,
            is_completed=True,
            time_completed=timezone.now(),
            ordinal=2,
            semester=SiteConfig.get().active_semester,
        )

        response = self.assert200('quests:quest_user_status', args=[self.quest.id])
        statuses = {entry['user'].username: entry['status'] for entry in response.context['user_status_list']}
        self.assertEqual(statuses[self.student1.username], 'Awaiting Approval')

    def test_quest_user_status__default_scope_falls_back_to_active_when_no_blocks(self):
        """The default scope is the teacher's own blocks, but falls back to all active students when
        they teach none, so the page isn't empty (issue #1973)."""
        response = self.client.get(reverse('quests:quest_user_status', args=[self.quest.id]))

        self.assertEqual(response.context['scope'], 'active')
        self.assertFalse(response.context['has_my_blocks'])
        self.assertEqual(len(response.context['user_status_list']), 3)

    def test_quest_user_status__scope_my_blocks_limits_to_taught_students(self):
        """scope=my_blocks lists only students in a course block the logged-in teacher teaches (#1973)."""
        block = baker.make('courses.Block', current_teacher=self.staff_user)
        course_student = self.student1.coursestudent_set.get(semester=SiteConfig.get().active_semester)
        course_student.block = block
        course_student.save()

        url = reverse('quests:quest_user_status', args=[self.quest.id]) + '?scope=my_blocks'
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['scope'], 'my_blocks')
        self.assertTrue(response.context['has_my_blocks'])
        usernames = [entry['user'].username for entry in response.context['user_status_list']]
        self.assertEqual(usernames, [self.student1.username])

    def test_quest_user_status__scope_my_blocks_spans_every_open_semester(self):
        """A teacher's group in the deck's other open semester is still their group (#2157 Phase 3).
        The current-students count already spans every open semester, so scoping my_blocks to the
        deck's default alone would count a student as current and then leave them out of the group
        their own teacher teaches."""
        other_semester = baker.make('courses.Semester', status=Semester.Status.OPEN)
        block = baker.make('courses.Block', current_teacher=self.staff_user)
        self.student1.coursestudent_set.all().delete()
        baker.make(
            'courses.CourseStudent', user=self.student1, semester=other_semester,
            block=block, course=baker.make('courses.Course'),
        )

        url = reverse('quests:quest_user_status', args=[self.quest.id]) + '?scope=my_blocks'
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        usernames = [entry['user'].username for entry in response.context['user_status_list']]
        self.assertEqual(usernames, [self.student1.username])

    def test_quest_user_status__completed_date_and_breakdown_groups(self):
        """Approved submissions expose a completion date, and the breakdown counts each of the three
        student groups (my blocks / current / active) — issue #1973."""
        approved_time = timezone.now()
        QuestSubmission.objects.create(
            quest=self.quest, user=self.student1, is_approved=True, is_completed=True,
            time_approved=approved_time, time_completed=approved_time, ordinal=1,
            semester=SiteConfig.get().active_semester,
        )

        response = self.client.get(reverse('quests:quest_user_status', args=[self.quest.id]) + '?scope=active')

        entries = {e['user'].username: e for e in response.context['user_status_list']}
        self.assertEqual(entries[self.student1.username]['completed'], approved_time)
        # a student without an approved submission has no completion date
        self.assertIsNone(entries[self.student2.username]['completed'])

        breakdown = {row['status']: row for row in response.context['status_breakdown']}
        self.assertEqual(breakdown['Approved']['current']['count'], 1)
        self.assertEqual(breakdown['Approved']['active']['count'], 1)
        # the teacher teaches no blocks in this test, so the my_blocks column is empty
        self.assertEqual(breakdown['Approved']['my_blocks']['count'], 0)

    def test_quest_user_status__headings_and_current_scope_labels(self):
        """The page shows the 'Status Summary Stats' and 'Status by Student' headings, and uses the
        'current' scope label instead of 'enrolled' (#2115)."""
        response = self.client.get(reverse('quests:quest_user_status', args=[self.quest.id]))

        self.assertContains(response, 'Status Summary Stats')
        self.assertContains(response, 'Status by Student')
        # The scope button/column reads "Current", not the old "enrolled" wording.
        self.assertContains(response, '?scope=current')
        self.assertNotContains(response, '?scope=enrolled')

    def test_quest_user_status__scope_current_lists_students_in_a_course(self):
        """scope=current lists students registered in a course this active semester (#2115)."""
        response = self.client.get(reverse('quests:quest_user_status', args=[self.quest.id]) + '?scope=current')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['scope'], 'current')
        usernames = [entry['user'].username for entry in response.context['user_status_list']]
        self.assertIn(self.student1.username, usernames)

    def test_quest_user_status__started_but_not_submitted_shows_in_progress(self):
        """A submission that has been started but not completed/returned/approved shows In Progress."""
        QuestSubmission.objects.create(
            quest=self.quest, user=self.student1, is_approved=False, is_completed=False,
            ordinal=1, semester=SiteConfig.get().active_semester,
        )

        response = self.client.get(reverse('quests:quest_user_status', args=[self.quest.id]) + '?scope=active')

        statuses = {entry['user'].username: entry['status'] for entry in response.context['user_status_list']}
        self.assertEqual(statuses[self.student1.username], 'In Progress')

    def test_quest_user_status__unknown_scope_falls_back(self):
        """An unrecognised ?scope value is treated as the default (and then falls back to all active
        students when the teacher teaches no blocks)."""
        response = self.client.get(reverse('quests:quest_user_status', args=[self.quest.id]) + '?scope=bogus')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['scope'], 'active')

    def test_quest_user_status__export_button_shown_when_user_can_export(self):
        """A user who may export to the Shared Library gets the export button on the status page.

        This page includes the same quest button bar as the detail page, and the bar
        asks the `can_export_to_library` tag itself, so the export button appears here
        exactly as it does everywhere else the bar renders (issue #2536).
        """
        site_config = SiteConfig.get()
        site_config.allow_staff_export = True
        site_config.enable_shared_library = True
        site_config.full_clean()
        site_config.save()

        response = self.client.get(reverse('quests:quest_user_status', args=[self.quest.id]))

        self.assertContains(response, 'Export this quest to the Library')

    def test_quest_user_status__export_button_hidden_when_library_disabled(self):
        """With the Shared Library turned off, the status page offers no export button."""
        site_config = SiteConfig.get()
        site_config.enable_shared_library = False
        site_config.full_clean()
        site_config.save()

        response = self.client.get(reverse('quests:quest_user_status', args=[self.quest.id]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Export this quest to the Library')


class QuestCRUDViewsTest(ByteDeckTenantTestCase):
    """ Tests for:

        class QuestCreate(NonPublicOnlyViewMixin, UserPassesTestMixin, CreateView)
        class QuestDelete(NonPublicOnlyViewMixin, UserPassesTestMixin, DeleteView)
        class QuestUpdate(NonPublicOnlyViewMixin, UserPassesTestMixin, UpdateView)
    """

    @classmethod
    def setUpTestData(cls):
        """Create a teacher, a student, and minimal valid quest form data shared across the tests."""
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.test_student = User.objects.create_user('test_student')

        cls.minimal_valid_form_data = {
            'name': "Test Quest",  # only blank required field
            # these fields are required but they have defaults
            'xp': 0,
            'max_repeats': 0,
            'max_xp': -1,
            'hours_between_repeats': 0,
            'sort_order': 0,
            'date_available': "2006-10-25",
            'time_available': "14:30:59",
        }

    def _make_TA(self, username='test_ta'):
        """Create and return a TA (a student with permission to work on quest drafts).

        Profiles are created automatically by a User post_save signal, so the flag goes on
        the profile that already exists.
        """
        test_ta = User.objects.create_user(username)
        test_ta.profile.is_TA = True
        test_ta.profile.save()
        return test_ta

    def test_quest_form__quick_reply_field_below_tags(self):
        """The Quick Reply Text field renders below the Tags field on the quest form (#2114)."""
        self.client.force_login(self.test_teacher)
        content = self.client.get(reverse('quests:quest_create')).content.decode()
        self.assertIn('id_quick_reply', content)
        self.assertIn('id_tags', content)
        self.assertGreater(content.index('id_quick_reply'), content.index('id_tags'))

    def test_quest_form__has_unsaved_changes_guard(self):
        """The quest create and edit forms opt into the unsaved-changes warning, and the guard script is loaded (#192)."""
        self.client.force_login(self.test_teacher)
        quest = Quest.objects.create(**self.minimal_valid_form_data)

        for url in (reverse('quests:quest_create'), reverse('quests:quest_update', args=[quest.pk])):
            response = self.client.get(url)
            self.assertContains(response, 'data-warn-unsaved')
            self.assertContains(response, 'warn-unsaved-changes.js')

    def test_quest_form__manage_questions_button_links_to_the_quests_questions(self):
        """Editing a quest offers a Manage Questions button linking to that quest's question list (#2347)."""
        self.client.force_login(self.test_teacher)
        quest = Quest.objects.create(**self.minimal_valid_form_data)

        response = self.client.get(reverse('quests:quest_update', args=[quest.pk]))

        # assert the label and the href together, so the test can't pass on a button that
        # merely sits near an unrelated occurrence of the URL
        questions_url = reverse('questions:list', args=[quest.pk])
        self.assertContains(response, f'href="{questions_url}">Manage Questions</a>')

    def test_quest_form__create_and_add_questions_button_when_creating(self):
        """On the create form the questions button saves the new quest and goes on to its questions (#2971).

        There is no quest to hang questions on until it's saved, so the button is a submit
        button rather than a link to a question list that doesn't exist yet.
        """
        self.client.force_login(self.test_teacher)

        content = self.client.get(reverse('quests:quest_create')).content.decode()

        self.assertIn('<button type="submit" name="add_questions" class="btn btn-default">Create and Add Questions</button>', content)
        self.assertNotIn('/questions/quest/', content)

    def test_quest_form__submission_questions_section_lists_the_quests_questions(self):
        """Editing a quest shows its questions in a Submission Questions section of the form (#2971).

        Each Add, Edit and Delete link carries `next` back to this form, opened at the section,
        so the teacher returns to the quest once the question is saved.
        """
        from questions.models import Question

        self.client.force_login(self.test_teacher)
        quest = Quest.objects.create(**self.minimal_valid_form_data)
        question = baker.make(Question, quest=quest, ordinal=1, instructions="Name a colour")

        content = self.client.get(reverse('quests:quest_update', args=[quest.pk])).content.decode()

        self.assertIn('Submission Questions', content)
        self.assertIn('id="submission-questions"', content)
        self.assertIn("Name a colour", content)
        back_here = f"?next={reverse('quests:quest_update', args=[quest.pk])}%23submission-questions"
        self.assertIn(reverse('questions:create', args=[quest.pk, 'short_answer']) + back_here, content)
        self.assertIn(reverse('questions:create', args=[quest.pk, 'file_upload']) + back_here, content)
        self.assertIn(question.get_absolute_url() + back_here, content)
        self.assertIn(reverse('questions:delete', args=[quest.pk, question.pk]) + back_here, content)

    def test_quest_form__submission_questions_section_names_the_table_url(self):
        """The section's table carries the URL the reorder script redraws it from after a move
        whose answer was lost, asking for the table as the quest form draws it (#2971)."""
        self.client.force_login(self.test_teacher)
        quest = Quest.objects.create(**self.minimal_valid_form_data)

        content = self.client.get(reverse('quests:quest_update', args=[quest.pk])).content.decode()

        self.assertIn(f'data-table-url="{reverse("questions:table", args=[quest.pk])}?in_quest_form=1"', content)

    def test_quest_form__submission_questions_section_nests_no_forms(self):
        """The section's move arrows are buttons, not forms, because the section is inside the quest's form (#2971).

        A browser drops a <form> nested in another, so an arrow inside one would submit the
        quest form instead. Each arrow carries its move URL for the script that posts it.
        """
        from questions.models import Question

        self.client.force_login(self.test_teacher)
        quest = Quest.objects.create(**self.minimal_valid_form_data)
        question = baker.make(Question, quest=quest, ordinal=1)

        content = self.client.get(reverse('quests:quest_update', args=[quest.pk])).content.decode()

        self.assertNotIn('question-move-form', content)
        move_up = reverse('questions:move', args=[quest.pk, question.pk, 'up'])
        self.assertIn(f'data-move-url="{move_up}"', content)
        self.assertIn('question-table.js', content)

    def test_quest_form__submission_questions_section_offers_create_and_add_when_creating(self):
        """A new quest's Submission Questions section explains that the quest is saved first, with the button that does (#2971)."""
        self.client.force_login(self.test_teacher)

        content = self.client.get(reverse('quests:quest_create')).content.decode()

        self.assertIn('id="submission-questions"', content)
        # once in the top row of buttons and once in the section
        self.assertEqual(content.count('name="add_questions"'), 2)

    def test_quest_form__submission_questions_section_hidden_from_tas(self):
        """TAs can't manage questions (staff-only), so their quest form has no Submission Questions section (#2971)."""
        test_ta = self._make_TA('test_ta_question_section')
        self.client.force_login(test_ta)
        quest = Quest.objects.create(**self.minimal_valid_form_data, editor=test_ta, published=False)

        for url in (reverse('quests:quest_create'), reverse('quests:quest_update', args=[quest.pk])):
            content = self.client.get(url).content.decode()
            self.assertNotIn('id="submission-questions"', content)
            self.assertNotIn('add_questions', content)

    def test_quest_form__submission_questions_section_hidden_from_a_former_ta_still_editing_a_draft(self):
        """A student who was a TA can still edit a draft they're the editor of, but isn't staff, so they get
        the TA form, without the Submission Questions section and its solutions and marker notes (#2971)."""
        from questions.models import Question

        former_ta = self._make_TA('former_ta_question_section')
        quest = Quest.objects.create(**self.minimal_valid_form_data, editor=former_ta, published=False)
        baker.make(Question, quest=quest, ordinal=1, instructions="Name a colour")
        former_ta.profile.is_TA = False
        former_ta.profile.save()
        self.client.force_login(former_ta)

        response = self.client.get(reverse('quests:quest_update', args=[quest.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.context['form'], TAQuestForm)
        self.assertNotContains(response, 'id="submission-questions"')
        self.assertNotContains(response, "Name a colour")

    def test_quest_form__no_create_and_add_questions_for_staff_who_are_also_tas(self):
        """Staff who are also TAs get the TA form, which has no Submission Questions section for
        Create and Add Questions to open, so it isn't offered; plain Create still is (#2971)."""
        staff_ta = self._make_TA('staff_ta_question_section')
        staff_ta.is_staff = True
        staff_ta.save()
        self.client.force_login(staff_ta)

        response = self.client.get(reverse('quests:quest_create'))

        self.assertIsInstance(response.context['form'], TAQuestForm)
        self.assertNotContains(response, 'add_questions')
        self.assertContains(response, 'value="Create"')

    def test_quest_create__create_and_add_questions_returns_to_the_form_at_its_questions(self):
        """Create and Add Questions saves the quest and opens its edit form at Submission Questions (#2971)."""
        self.client.force_login(self.test_teacher)

        response = self.client.post(
            reverse('quests:quest_create'), data={**self.minimal_valid_form_data, 'add_questions': ''})

        quest = Quest.objects.get(name="Test Quest")
        self.assertRedirects(
            response, reverse('quests:quest_update', args=[quest.pk]) + '#submission-questions', fetch_redirect_response=False)

    def test_quest_create__create_and_add_questions_for_an_archived_quest_goes_to_the_quest(self):
        """A quest saved as archived has no edit form to come back to (the form looks quests up
        among those not archived), so Create and Add Questions lands on the quest's page, as plain
        Create does, and the page opens (#2971)."""
        self.client.force_login(self.test_teacher)

        response = self.client.post(
            reverse('quests:quest_create'), data={**self.minimal_valid_form_data, 'archived': True, 'add_questions': ''})

        quest = Quest.objects.all_including_archived().get(name="Test Quest")
        self.assertTrue(quest.archived)
        self.assertRedirects(response, quest.get_absolute_url())

    def test_quest_create__plain_create_goes_to_the_new_quest(self):
        """The ordinary Create button still lands on the new quest's page."""
        self.client.force_login(self.test_teacher)

        response = self.client.post(reverse('quests:quest_create'), data=self.minimal_valid_form_data)

        quest = Quest.objects.get(name="Test Quest")
        self.assertRedirects(response, quest.get_absolute_url(), fetch_redirect_response=False)

    def test_quest_form__manage_questions_button_hidden_from_tas(self):
        """TAs can edit their draft quests but can't manage questions (staff-only), so they don't see the button (#2347)."""
        test_ta = User.objects.create_user('test_ta_questions')
        test_ta.profile.is_TA = True  # profiles are created automatically via User post_save signal
        test_ta.profile.save()
        self.client.force_login(test_ta)

        # a TA may only edit an unpublished quest they are the editor of
        quest = Quest.objects.create(**self.minimal_valid_form_data, editor=test_ta, published=False)

        content = self.client.get(reverse('quests:quest_update', args=[quest.pk])).content.decode()

        self.assertNotIn('Manage Questions', content)
        self.assertNotIn(reverse('questions:list', args=[quest.pk]), content)

    def test_quest_create__teacher_can_create_and_delete(self):
        """Teachers can create quests and delete both live and archived quests."""
        # simulate a logged in teacher
        self.client.force_login(self.test_teacher)

        # Can access the Create view
        self.assert200('quests:quest_create')

        response = self.client.post(
            reverse('quests:quest_create'),
            data=self.minimal_valid_form_data
        )

        # Get the newest Quest
        new_quest = Quest.objects.latest('datetime_created')
        self.assertEqual(new_quest.name, "Test Quest")
        # if successful, should redirect to the new quest
        self.assertRedirects(response, new_quest.get_absolute_url())

        # now let's delete
        response = self.client.post(reverse('quests:quest_delete', args=[new_quest.id]))
        self.assertRedirects(response, reverse('quests:quests'))

        # shouldn't exist anymore now that we deleted it!
        with self.assertRaises(Quest.DoesNotExist):
            Quest.objects.get(id=new_quest.id)

        # now test deletion of an archived quest
        archived_quest = Quest.objects.create(**self.minimal_valid_form_data, archived=True)
        self.assertTrue(Quest.objects.all_including_archived().filter(id=archived_quest.id).exists())

        # delete archived quest
        response = self.client.post(reverse('quests:quest_delete', args=[archived_quest.id]))
        self.assertRedirects(response, reverse('quests:quests'))
        with self.assertRaises(Quest.DoesNotExist):
            Quest.objects.get(id=archived_quest.id)

    def test_quest_create__TA_creates_drafts_and_deletes_own(self):
        """TAs can create draft quests (as editor) and delete their own but not others'."""
        # simulate a logged in TA (teaching assistant = a student with extra permissions)
        test_ta = self._make_TA()
        self.client.force_login(test_ta)

        # Can access the Create view
        self.assert200('quests:quest_create')

        # Post the form view to create a new quest
        response = self.client.post(reverse('quests:quest_create'), data=self.minimal_valid_form_data)

        # Confirm Quest object was created
        new_quest = Quest.objects.latest('datetime_created')
        self.assertEqual(new_quest.name, "Test Quest")

        # Should redirect to the new quest:
        self.assertRedirects(response, new_quest.get_absolute_url())

        # Confirm the quest is a draft and not published
        self.assertFalse(new_quest.published)
        # also they should be the quest's editor
        self.assertEqual(new_quest.editor, test_ta)

        # They can delete their own quests
        response = self.client.post(reverse('quests:quest_delete', args=[new_quest.id]))
        self.assertRedirects(response, reverse('quests:quests'))

        # shouldn't exist anymore now that we deleted it!
        with self.assertRaises(Quest.DoesNotExist):
            Quest.objects.get(id=new_quest.id)

        # But they can't delete other quests, permission denied
        other_quest = baker.make(Quest)
        response = self.client.post(reverse('quests:quest_delete', args=[other_quest.id]))
        self.assertEqual(response.status_code, 403)

    def test_quest_update__archived_quest_success_url_is_quest_list(self):
        """After updating an archived quest, get_success_url points at the quest list (not the hidden quest)."""
        from quest_manager.views import QuestUpdate

        view = QuestUpdate()
        view.object = baker.make(Quest, archived=True)
        self.assertEqual(view.get_success_url(), reverse("quests:quests"))

    def test_quest_update__teacher_can_update(self):
        """Teachers can access the update view and save changes to any quest."""
        # simulate a logged in teacher
        self.client.force_login(self.test_teacher)

        # make a quest for us to update, use the form data so easier to track what we're updating
        # and so we have access to all the other fields we need to post
        quest_to_update = Quest.objects.create(**self.minimal_valid_form_data)

        # Can't access Update view for a quest in which they aren't the editor
        self.assert200('quests:quest_update', kwargs={'pk': quest_to_update.pk})

        # Change the name of the quest, in the form data
        updated_quest_data = self.minimal_valid_form_data
        updated_quest_data['name'] = "Updated Name"

        # Can post form and save updates
        response = self.client.post(
            reverse('quests:quest_update', kwargs={'pk': quest_to_update.pk}),
            data=updated_quest_data
        )

        # Should redirect to the edited quest:
        self.assertRedirects(response, quest_to_update.get_absolute_url())

        # Confrim quest was updated
        quest_to_update.refresh_from_db()
        self.assertEqual(quest_to_update.name, "Updated Name")

    def test_quest_update__keeps_an_unpublished_campaign(self):
        """Editing a quest in an unpublished campaign shows that campaign selected, marked
        "(unpublished)", and saving the form keeps the quest in it (#2965)."""
        self.client.force_login(self.test_teacher)
        draft = baker.make(Category, title="Draft Campaign", published=False)
        quest = Quest.objects.create(**self.minimal_valid_form_data, campaign=draft)
        url = reverse('quests:quest_update', kwargs={'pk': quest.pk})

        soup = BeautifulSoup(self.client.get(url).content, 'html.parser')
        selected = soup.select_one('select[name="campaign"] option[selected]')
        self.assertIsNotNone(selected)
        self.assertEqual(selected['value'], str(draft.pk))
        self.assertEqual(selected.get_text(), "Draft Campaign (unpublished)")

        response = self.client.post(url, data={**self.minimal_valid_form_data, 'campaign': draft.pk})
        self.assertRedirects(response, quest.get_absolute_url())
        quest.refresh_from_db()
        self.assertEqual(quest.campaign, draft)

    def test_quest_detail__marks_an_unpublished_campaign(self):
        """A quest's page marks its campaign "(unpublished)" when the campaign isn't published, so
        a teacher can see why students don't have the quest (#2965)."""
        self.client.force_login(self.test_teacher)
        draft = baker.make(Category, title="Draft Campaign", published=False)
        live = baker.make(Category, title="Live Campaign", published=True)
        draft_quest = Quest.objects.create(**self.minimal_valid_form_data, campaign=draft)
        live_quest = Quest.objects.create(**{**self.minimal_valid_form_data, 'name': "Live Quest"}, campaign=live)

        self.assertContains(self.client.get(draft_quest.get_absolute_url()), "Draft Campaign (unpublished)</a>")
        live_response = self.client.get(live_quest.get_absolute_url())
        self.assertContains(live_response, "Live Campaign</a>")
        self.assertNotContains(live_response, "(unpublished)")

    def test_quest_update__new_prerequisite_names_the_map_the_quest_joins(self):
        """Giving a quest a prerequisite that sits on a map puts the quest on that map, so the
        message names that map, though nothing of the quest is drawn there yet (#2847)."""
        self.client.force_login(self.test_teacher)
        config = SiteConfig.get()
        config.map_auto_update = True
        config.full_clean()
        config.save()
        quest_to_update = baker.make(Quest)
        prerequisite = baker.make(Quest, name="Intro to Game Design")
        scape = CytoScape.generate_map(prerequisite, name="Game Design Map")
        self.assertFalse(CytoScape.objects.get_related_maps(quest_to_update).exists())

        self.minimal_valid_form_data['new_quest_prerequisite'] = prerequisite.id
        response = self.client.post(
            reverse('quests:quest_update', kwargs={'pk': quest_to_update.pk}), data=self.minimal_valid_form_data,
        )

        messages = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any('being updated' in m and scape.name in m for m in messages), messages)

    def test_quest_update__ta_can_update_own_draft(self):
        """TAs can update only their own unpublished quests, not published ones or others'."""
        # simulate a logged in TA (teaching assistant = a student with extra permissions)
        test_ta = self._make_TA()
        self.client.force_login(test_ta)

        # make a quest for us to update, use the form data so easier to track what we're updating
        # and so we have access to all the other fields we need to post
        quest_to_update = Quest.objects.create(**self.minimal_valid_form_data)

        # Can't access Update view for a quest in which they aren't the editor
        self.assert403('quests:quest_update', kwargs={'pk': quest_to_update.pk})

        # make them the editor so they can update
        quest_to_update.editor = test_ta
        quest_to_update.save()

        # Still can't access Update view becuase the quest is published
        # Don't want TA's editing "live" quests
        self.assert403('quests:quest_update', kwargs={'pk': quest_to_update.pk})

        quest_to_update.published = False
        quest_to_update.save()

        self.assert200('quests:quest_update', kwargs={'pk': quest_to_update.pk})

        # Change the name of the quest, in the form data
        updated_quest_data = self.minimal_valid_form_data
        updated_quest_data['name'] = "Updated Name"

        # Can post form and save updates
        response = self.client.post(
            reverse('quests:quest_update', kwargs={'pk': quest_to_update.pk}),
            data=updated_quest_data
        )

        # Should redirect to the edited quest:
        self.assertRedirects(response, quest_to_update.get_absolute_url())

        # Confrim quest was updated
        quest_to_update.refresh_from_db()
        self.assertEqual(quest_to_update.name, "Updated Name")

    def test_quest_update__scape_message_on_update_and_delete(self):
        """ Checks if delete and update function gives a success message when a quest is related to map """
        # setup
        quest = baker.make(Quest)
        scape = CytoScape.generate_map(quest, name='unique scape name')

        self.client.force_login(self.test_teacher)

        # test messages for quest_update
        response = self.client.post(reverse('quests:quest_update', args=[quest.id]), data=self.minimal_valid_form_data)
        messages = list(response.wsgi_request._messages)  # unittest dont carry messages when redirecting
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(messages), 1)
        self.assertIn(scape.name, str(messages[0]))

        # to clear any messages before next test
        self.assert200('quests:')

        # test messages for quest_delete
        response = self.client.post(reverse('quests:quest_delete', args=[quest.id]))
        messages = list(response.wsgi_request._messages)  # unittest dont carry messages when redirecting
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(messages), 1)
        self.assertIn(scape.name, str(messages[0]))

    def test_quest_create__TA_publishing_is_overridden(self):
        """A TA who posts published (the field is on their form, only hidden) still gets a draft
        with themselves as editor: QuestFormViewMixin.form_valid overrides both, so a hand-made
        POST can't put a TA's quest in front of students.
        """
        test_ta = self._make_TA()
        self.client.force_login(test_ta)

        form_data = {
            **self.minimal_valid_form_data,
            'published': True,
            'editor': self.test_teacher.id,  # and they can't hand the draft to someone else
        }
        response = self.client.post(reverse('quests:quest_create'), data=form_data)

        new_quest = Quest.objects.latest('datetime_created')
        self.assertRedirects(response, new_quest.get_absolute_url())
        self.assertFalse(new_quest.published)
        self.assertEqual(new_quest.editor, test_ta)

    def test_quest_update__TA_publishing_their_draft_is_overridden(self):
        """The same override applies when a TA updates the draft they own: it stays unpublished
        and stays theirs, so publishing remains a teacher's decision.
        """
        test_ta = self._make_TA()
        quest = Quest.objects.create(**self.minimal_valid_form_data)
        quest.editor = test_ta
        quest.published = False
        quest.save()
        self.client.force_login(test_ta)

        form_data = {**self.minimal_valid_form_data, 'published': True, 'editor': test_ta.id}
        response = self.client.post(reverse('quests:quest_update', args=[quest.pk]), data=form_data)

        self.assertRedirects(response, quest.get_absolute_url())
        quest.refresh_from_db()
        self.assertFalse(quest.published)
        self.assertEqual(quest.editor, test_ta)

    def test_quest_create__TA_cannot_set_the_restricted_fields_by_post(self):
        """A TA who hand-posts the fields their form leaves off gets none of them: the new quest
        is an ordinary draft of their own, not archived and not available outside a course (#2384).
        """
        test_ta = self._make_TA()
        self.client.force_login(test_ta)

        form_data = {
            **self.minimal_valid_form_data,
            'published': True,
            'editor': self.test_teacher.id,
            'archived': True,
            'available_outside_course': True,
        }
        response = self.client.post(reverse('quests:quest_create'), data=form_data)

        # an archived quest drops out of the default manager, so look it up either way and let
        # the assertions below name what actually went wrong
        new_quest = Quest.objects.all_including_archived().latest('datetime_created')
        self.assertFalse(new_quest.published)
        self.assertEqual(new_quest.editor, test_ta)
        self.assertFalse(new_quest.archived)
        self.assertFalse(new_quest.available_outside_course)
        self.assertRedirects(response, new_quest.get_absolute_url())

    def test_quest_update__TA_post_leaves_the_teachers_settings_alone(self):
        """A TA editing a draft can't clear the settings a teacher made, whether by posting a new
        value or by omitting the field: neither is bound to their form, so both are left alone (#2384).
        """
        test_ta = self._make_TA()
        quest = Quest.objects.create(**self.minimal_valid_form_data)
        quest.editor = test_ta
        quest.published = False
        quest.available_outside_course = True  # a teacher's setting, absent from the TA's form
        quest.save()
        self.client.force_login(test_ta)

        # 'available_outside_course' is omitted entirely, which for a bound BooleanField would
        # read as False; 'archived' is posted as True to show a claimed value is ignored too.
        form_data = {**self.minimal_valid_form_data, 'name': "Edited by the TA", 'archived': True}
        response = self.client.post(reverse('quests:quest_update', args=[quest.pk]), data=form_data)

        self.assertRedirects(response, quest.get_absolute_url())
        quest.refresh_from_db()
        self.assertEqual(quest.name, "Edited by the TA")
        self.assertTrue(quest.available_outside_course)
        self.assertFalse(quest.archived)

    def test_quest_update__teacher_publishing_removes_the_editor(self):
        """When a teacher publishes a TA's draft, the TA's editor access is removed with it, so
        they can no longer edit a quest students are now working on.
        """
        test_ta = self._make_TA()
        quest = Quest.objects.create(**self.minimal_valid_form_data)
        quest.editor = test_ta
        quest.published = False
        quest.save()
        self.client.force_login(self.test_teacher)

        form_data = {**self.minimal_valid_form_data, 'published': True, 'editor': test_ta.id}
        response = self.client.post(reverse('quests:quest_update', args=[quest.pk]), data=form_data)

        self.assertRedirects(response, quest.get_absolute_url())
        quest.refresh_from_db()
        self.assertTrue(quest.published)
        self.assertIsNone(quest.editor)
        # and the TA has indeed lost access to it
        self.assertFalse(quest.is_editable(test_ta))

    def test_quest_update__teacher_leaving_a_quest_unpublished_keeps_the_editor(self):
        """A teacher editing a draft without publishing it leaves the TA as editor, so the TA can
        keep working on it.
        """
        test_ta = self._make_TA()
        quest = Quest.objects.create(**self.minimal_valid_form_data)
        quest.editor = test_ta
        quest.published = False
        quest.save()
        self.client.force_login(self.test_teacher)

        # 'published' is a checkbox: leaving it out of the POST is how the form says "draft"
        form_data = {**self.minimal_valid_form_data, 'editor': test_ta.id}
        response = self.client.post(reverse('quests:quest_update', args=[quest.pk]), data=form_data)

        self.assertRedirects(response, quest.get_absolute_url())
        quest.refresh_from_db()
        self.assertFalse(quest.published)
        self.assertEqual(quest.editor, test_ta)

    def test_quest_create__with_new_prereqs(self):
        """ Add a quest and badge prereq during quest creation """
        self.client.force_login(self.test_teacher)
        self.minimal_valid_form_data['new_quest_prerequisite'] = baker.make(Quest).id
        self.minimal_valid_form_data['new_badge_prerequisite'] = baker.make('badges.Badge').id
        response = self.client.post(reverse('quests:quest_create'), data=self.minimal_valid_form_data)
        new_quest = Quest.objects.latest('datetime_created')
        self.assertRedirects(response, new_quest.get_absolute_url())
        self.assertEqual(new_quest.prereqs().count(), 2)

    def _set_default_quest_prerequisite(self, badge):
        """Set the deck's default quest prerequisite (Site Configuration) to `badge`, or to none.

        The cached SiteConfig outlives the test's rollback, so it's cleared once the test is done.
        """
        config = SiteConfig.get()
        config.default_quest_prerequisite = badge
        config.save()
        self.addCleanup(cache.clear)

    def test_quest_create__starts_with_the_default_prerequisite(self):
        """The create form comes up with the deck's default quest prerequisite chosen as the new quest's
        badge prerequisite, for a teacher and for a TA (#276)."""
        default_badge = baker.make(Badge, name="Default Badge")
        self._set_default_quest_prerequisite(default_badge)

        for user in (self.test_teacher, self._make_TA()):
            self.client.force_login(user)
            response = self.client.get(reverse('quests:quest_create'))

            self.assertEqual(response.context['form'].initial['new_badge_prerequisite'], default_badge)
            badge_select = BeautifulSoup(response.content, 'html.parser').find('select', attrs={'name': 'new_badge_prerequisite'})
            self.assertEqual([option['value'] for option in badge_select.find_all('option', selected=True)], [str(default_badge.pk)])

    def test_quest_create__without_a_default_prerequisite(self):
        """With no default quest prerequisite set, the create form leaves the badge prerequisite empty (#276)."""
        self._set_default_quest_prerequisite(None)
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:quest_create'))

        self.assertNotIn('new_badge_prerequisite', response.context['form'].initial)

    def test_quest_create__default_prerequisite_deleted_while_the_config_is_cached(self):
        """Deleting the default badge clears the setting without saving the SiteConfig, so the cached
        config still holds the badge's id: the create form opens anyway, with no badge filled in (#276)."""
        default_badge = baker.make(Badge)
        default_badge_id = default_badge.id  # delete() clears the instance's id
        self._set_default_quest_prerequisite(default_badge)
        SiteConfig.get()  # cache the config while it names the badge
        default_badge.delete()
        self.assertEqual(SiteConfig.get().default_quest_prerequisite_id, default_badge_id)
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:quest_create'))

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('new_badge_prerequisite', response.context['form'].initial)

    def test_quest_update__with_new_prereqs(self):
        """ Add a quest and badge prereq during quest editing, also overwrite existing prereqs with new ones on update """
        self.client.force_login(self.test_teacher)
        quest_to_update = baker.make(Quest)
        self.assertEqual(quest_to_update.prereqs().count(), 0)

        self.minimal_valid_form_data['new_quest_prerequisite'] = baker.make(Quest, name="new-prereq-quest").id
        self.minimal_valid_form_data['new_badge_prerequisite'] = baker.make('badges.Badge', name="new-prereq-badge").id
        response = self.client.post(
            reverse('quests:quest_update', kwargs={'pk': quest_to_update.pk}),
            data=self.minimal_valid_form_data
        )
        self.assertRedirects(response, quest_to_update.get_absolute_url())
        self.assertEqual(quest_to_update.prereqs().count(), 2)
        self.assertIn("new-prereq-quest", str(quest_to_update.prereqs()))
        self.assertIn("new-prereq-badge", str(quest_to_update.prereqs()))

        # now update again, overwriting existing prereqs:
        self.minimal_valid_form_data['new_quest_prerequisite'] = baker.make(Quest, name="new-prereq-quest2").id
        self.minimal_valid_form_data['new_badge_prerequisite'] = ''

        response = self.client.post(
            reverse('quests:quest_update', kwargs={'pk': quest_to_update.pk}),
            data=self.minimal_valid_form_data
        )
        self.assertRedirects(response, quest_to_update.get_absolute_url())
        self.assertEqual(quest_to_update.prereqs().count(), 1)
        self.assertIn("new-prereq-quest2", str(quest_to_update.prereqs()))


# Can't test any forms with this DAL widget because content_types isn't available yet.
class QuestPrereqsUpdate(ByteDeckTenantTestCase):
    """ These tests are mostly of the prerequisites app's ObjectPrereqsFormView and PrereqFormInline,
    However, the QuestPrereqsUpdate view is where those are both used.

    url(r'^(?P<pk>[0-9]+)/prereqs/edit/$', views.QuestPrereqsUpdate.as_view(), name='quest_prereqs_update'),
    """
    form_prefix = "prerequisites-prereq-parent_content_type-parent_object_id"

    @classmethod
    def setUpTestData(cls):
        """ Tests start with a parent_quest that has a single simple prereq --> prereq_quest"""
        cls.test_student = User.objects.create_user('test_student')
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.parent_quest = baker.make(Quest, name="Test Parent Quest")
        cls.prereq_quest = baker.make(Quest, name="Test Prereq Quest")
        cls.parent_quest.add_simple_prereqs([cls.prereq_quest])
        # The formset's hidden `id` field identifies the existing Prereq row, so
        # tests must post that Prereq's own pk. It only coincided with
        # parent_quest.pk on a fresh schema (aligned sequences); on a reused
        # schema the two diverge, so capture the real value here.
        cls.existing_prereq = cls.parent_quest.prereqs().first()

    def build_formset_form_data(self, form_prefix, form_number, **data):
        """ https://stackoverflow.com/a/62744916/2700631
        """
        form = {}
        for key, value in data.items():
            form_key = f"{form_prefix}-{form_number}-{key}"
            form[form_key] = value
        return form

    def build_formset_data(self, forms, form_prefix="form", **common_data):
        formset_dict = {
            f"{form_prefix}-TOTAL_FORMS": f"{len(forms)}",
            f"{form_prefix}-MAX_NUM_FORMS": "1000",
            f"{form_prefix}-INITIAL_FORMS": "1"
        }
        formset_dict.update(common_data)
        for i, form_data in enumerate(forms):
            form_dict = self.build_formset_form_data(form_prefix, form_number=i, **form_data)
            formset_dict.update(form_dict)
        return formset_dict

    def test_post__cancel_button_redirects_to_detail(self):
        """ Cancel button should redirect to the quest detail view """
        self.client.force_login(self.test_teacher)
        response = self.client.post(
            reverse('quests:quest_prereqs_update', kwargs={'pk': self.parent_quest.pk}),
            data={
                'object': self.parent_quest,
                'cancel': True
            }
        )
        self.assertRedirects(response, self.parent_quest.get_absolute_url())

    def test_post_save_button__defaults(self):
        """Posting the prereq back unchanged saves nothing: the view redirects to the quest
        detail page, the prereq keeps its original values, and no "Prerequisites have been
        updated" message is shown (the has_changed() early return, issue #1980).
        """
        self.client.force_login(self.test_teacher)

        ct = ContentType.objects.get_for_model(self.prereq_quest)

        forms_data = [
            {
                "prereq_object": f"{ct.id}-{self.prereq_quest.id}",
                "prereq_count": '1',
                # "or_prereq_object": None,
                "or_prereq_count": '1',
                "id": f'{self.existing_prereq.pk}'
            },
        ]

        formset_data = self.build_formset_data(forms_data, QuestPrereqsUpdate.form_prefix)
        response = self.client.post(
            reverse('quests:quest_prereqs_update', kwargs={'pk': self.parent_quest.pk}),
            data=formset_data
        )

        # If successfully submitted, the form should validate and then redirect to the quest's detail page
        # If get 200 then means probably a form is invalid.
        self.assertRedirects(response, self.parent_quest.get_absolute_url())

        # nothing was saved: the same single prereq, with the values it started with
        prereqs = self.parent_quest.prereqs()
        self.assertEqual(prereqs.count(), 1)
        unchanged_prereq = prereqs.get(pk=self.existing_prereq.pk)
        self.assertEqual(unchanged_prereq.prereq_object, self.prereq_quest)
        self.assertEqual(unchanged_prereq.prereq_count, 1)
        # the alternate (OR) half is still empty, as add_simple_prereqs left it: the form posts
        # or_prereq_count but no or_prereq_object, so a save would be free to write to these
        self.assertIsNone(unchanged_prereq.or_prereq_object)
        self.assertEqual(unchanged_prereq.or_prereq_count, 1)

        # and the teacher isn't told anything was updated
        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertFalse(any("Prerequisites have been updated" in m for m in messages))

    def test_post_save_button__delete(self):
        """Flagging the prereq for deletion (DELETE field true) removes it: the quest is left
        with no prerequisites and the Prereq row is gone from the database.
        """
        self.client.force_login(self.test_teacher)

        ct = ContentType.objects.get_for_model(self.prereq_quest)

        forms_data = [
            {
                "prereq_object": f"{ct.id}-{self.prereq_quest.id}",
                "prereq_count": '1',
                # "or_prereq_object": None,
                "or_prereq_count": '1',
                "id": f'{self.existing_prereq.pk}',
                "DELETE": 'on',
            },
        ]

        formset_data = self.build_formset_data(forms_data, QuestPrereqsUpdate.form_prefix)
        response = self.client.post(
            reverse('quests:quest_prereqs_update', kwargs={'pk': self.parent_quest.pk}),
            data=formset_data
        )

        # If successfully submitted, the form should validate and then redirect to the quest's detail page
        # If get 200 then means probably a form is invalid.
        self.assertRedirects(response, self.parent_quest.get_absolute_url())

        # the prereq was deleted, so the quest has none left
        self.assertEqual(self.parent_quest.prereqs().count(), 0)
        self.assertFalse(Prereq.objects.filter(pk=self.existing_prereq.pk).exists())

    def test_post_save_button__new_values(self):
        """New prereq data in the form changes the parent quest's prereqs: the existing row is
        updated in place to point at a different quest (with a new count), and the extra form
        adds a second prereq.
        """
        self.client.force_login(self.test_teacher)
        new_quest = baker.make(Quest, name="New Quest")
        new_quest_2 = baker.make(Quest, name="New Quest 2")
        ct = ContentType.objects.get_for_model(Quest)

        forms_data = [
            {
                "prereq_object": f"{ct.id}-{new_quest.id}",
                "prereq_count": '3',
                # "or_prereq_object": None,
                "or_prereq_count": '1',
                "id": f'{self.existing_prereq.pk}'
            },
            {
                "prereq_object": f"{ct.id}-{new_quest_2.id}",
                "prereq_count": '1',
                # "or_prereq_object": None,
                "or_prereq_count": '1',
                # An extra (new) form beyond INITIAL_FORMS=1: no existing id.
                "id": ''
            },
        ]

        formset_data = self.build_formset_data(forms_data, QuestPrereqsUpdate.form_prefix)
        response = self.client.post(
            reverse('quests:quest_prereqs_update', kwargs={'pk': self.parent_quest.pk}),
            data=formset_data
        )

        # If successfully submitted, the form should validate and then redirect to the quest's detail page
        # If get 200 then means probably a form is invalid.
        self.assertRedirects(response, self.parent_quest.get_absolute_url())

        # Check that the prereqs were updated
        self.parent_quest.refresh_from_db()
        prereqs = self.parent_quest.prereqs()
        self.assertEqual(prereqs.count(), 2)

        # the first form edited the existing prereq row rather than adding another one, so it
        # now requires new_quest (3 times) instead of the prereq_quest it was created with.
        # Looked up by pk because prereqs() is unordered.
        updated_prereq = prereqs.get(pk=self.existing_prereq.pk)
        self.assertEqual(updated_prereq.prereq_object, new_quest)
        self.assertEqual(updated_prereq.prereq_count, 3)

        # the second (extra) form added the other quest as a new prereq
        added_prereq = prereqs.exclude(pk=self.existing_prereq.pk).get()
        self.assertEqual(added_prereq.prereq_object, new_quest_2)
        self.assertEqual(added_prereq.prereq_count, 1)

    def _changed_formset_data(self):
        """Build POST data that changes the existing prereq (prereq_count 1 -> 3) so
        form.has_changed() is True and form_valid runs past its early return.

        Returns the formset POST-field dict for the request.
        """
        ct = ContentType.objects.get_for_model(self.prereq_quest)
        forms_data = [
            {
                "prereq_object": f"{ct.id}-{self.prereq_quest.id}",
                "prereq_count": '3',
                "or_prereq_count": '1',
                "id": f'{self.existing_prereq.pk}',
            },
        ]
        return self.build_formset_data(forms_data, QuestPrereqsUpdate.form_prefix)

    def test_form_valid__no_map_message_when_auto_update_disabled(self):
        """With SiteConfig.map_auto_update off, updating prereqs skips the related-maps lookup and
        adds no 'maps are being updated' message."""
        self.client.force_login(self.test_teacher)
        config = SiteConfig.get()
        config.map_auto_update = False
        config.full_clean()
        config.save()

        response = self.client.post(
            reverse('quests:quest_prereqs_update', kwargs={'pk': self.parent_quest.pk}),
            data=self._changed_formset_data(),
        )

        self.assertRedirects(response, self.parent_quest.get_absolute_url())
        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertFalse(any('being updated' in m for m in messages))

    def test_form_valid__map_message_names_the_map_an_or_prerequisite_joins(self):
        """An OR alternative that sits on a map puts the quest on that map: the message names it,
        though nothing of the quest is drawn there yet, and the rebuild queued for it draws the
        quest (#2847)."""
        from djcytoscape.models import CytoElement
        from djcytoscape.tasks import regenerate_map

        self.client.force_login(self.test_teacher)
        config = SiteConfig.get()
        config.map_auto_update = True
        config.full_clean()
        config.save()
        alternative = baker.make(Quest, name="Intro to Game Design")
        scape = CytoScape.generate_map(alternative, name='Game Design Map')
        self.assertFalse(CytoScape.objects.get_related_maps(self.parent_quest).exists())
        cache.clear()  # no regeneration of the map already claimed
        self.addCleanup(cache.clear)

        ct = ContentType.objects.get_for_model(self.prereq_quest)
        data = self.build_formset_data([{
            "prereq_object": f"{ct.id}-{self.prereq_quest.id}",
            "prereq_count": '1',
            "or_prereq_object": f"{ct.id}-{alternative.id}",
            "or_prereq_count": '1',
            "id": f'{self.existing_prereq.pk}',
        }], QuestPrereqsUpdate.form_prefix)
        with patch('djcytoscape.signals.regenerate_map.apply_async') as task:
            response = self.client.post(
                reverse('quests:quest_prereqs_update', kwargs={'pk': self.parent_quest.pk}), data=data,
            )

        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertTrue(any('being updated' in m and scape.name in m for m in messages), messages)

        # the rebuild the save queued covers the map, and draws the quest on it
        queued = {map_id for call in task.call_args_list for map_id in call.kwargs['args'][0]}
        self.assertIn(scape.id, queued)
        regenerate_map.apply(args=[[scape.id]]).get()
        labels = CytoElement.objects.all_for_scape(scape).values_list('label', flat=True)
        self.assertTrue(any(self.parent_quest.name in (label or '') for label in labels))

    def test_form_valid__map_message_when_related_map_exists(self):
        """With map_auto_update on and a map that includes the quest, updating its prereqs adds a
        message naming the map(s) being regenerated."""
        self.client.force_login(self.test_teacher)
        config = SiteConfig.get()
        config.map_auto_update = True
        config.full_clean()
        config.save()
        # a map whose initial (first) node is the quest whose prereqs are being edited, so
        # CytoScape.objects.get_related_maps(parent_quest) returns it
        scape = CytoScape.generate_map(self.parent_quest, name='Prereq Map')

        response = self.client.post(
            reverse('quests:quest_prereqs_update', kwargs={'pk': self.parent_quest.pk}),
            data=self._changed_formset_data(),
        )

        self.assertRedirects(response, self.parent_quest.get_absolute_url())
        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertTrue(any('being updated' in m and scape.name in m for m in messages))

        # the edit itself was saved: the same prereq row, with its new count
        self.assertEqual(self.parent_quest.prereqs().get(pk=self.existing_prereq.pk).prereq_count, 3)


class QuestCopyViewTest(ByteDeckTenantTestCase):
    """ Tests for:

            def quest_copy(request, quest_id):

            via

            url(r'^(?P<quest_id>[0-9]+)/copy/$', views.quest_copy, name='quest_copy'),
    """

    @classmethod
    def setUpTestData(cls):
        """Create a student, teacher, TA, a tagged quest, and valid copy form data shared across the tests."""
        cls.test_student = User.objects.create_user('test_student')
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)

        cls.quest = baker.make(Quest, name="Test Quest")
        cls.quest.tags.add('tag')
        # Capture the real tag pk -- sequences aren't reset across reused-schema
        # classes, so the "tag" created here is not guaranteed to be pk 1.
        cls.tag = cls.quest.tags.get(name="tag")

        # simulate a logged in TA (teaching assistant = a student with extra permissions)
        cls.test_ta = User.objects.create_user('test_ta')
        cls.test_ta.profile.is_TA = True  # profiles are create automatically via User post_save signal
        cls.test_ta.profile.save()

        cls.valid_copy_form_data = generate_form_data(model=Quest)
        cls.valid_copy_form_data.update({
            # for testing
            'name': 'Test Quest - COPY',
            'tags': [cls.tag.pk],
            'new_quest_prerequisite': cls.quest.id,

            # validation error
            'date_available': '2006-10-25',
        })

    def test_quest_copy__teacher_get_initial_values(self):
        """ initial values in form GET is the same as the self.quest (quest that is being copied)  """
        self.client.force_login(self.test_teacher)

        get_response = self.assert200('quests:quest_copy', args=[self.quest.id])

        # Get the data from the form  (initial visit to the page)
        form_data = get_response.context['form'].initial

        # Quest name should have changed
        self.assertEqual(form_data['name'], 'Test Quest - COPY')
        # Tags should be the same as original
        self.assertEqual(list(form_data['tags'].values_list('name', flat=True)), ['tag'])
        # And by default form should have prereq set
        self.assertEqual(form_data['new_quest_prerequisite'], self.quest)

    def test_quest_copy__leaves_out_the_default_prerequisite(self):
        """A copy's prerequisite is the quest it was copied from, so the form doesn't also fill in the
        deck's default quest prerequisite as a badge prerequisite (#276)."""
        config = SiteConfig.get()
        config.default_quest_prerequisite = baker.make(Badge)
        config.save()
        self.addCleanup(cache.clear)  # the cached SiteConfig outlives the test's rollback
        self.client.force_login(self.test_teacher)

        form_data = self.assert200('quests:quest_copy', args=[self.quest.id]).context['form'].initial

        self.assertEqual(form_data['new_quest_prerequisite'], self.quest)
        self.assertNotIn('new_badge_prerequisite', form_data)

    def test_quest_copy__teacher_post_creates_copy(self):
        """ values after being saved is the same as copied quest + '- COPY' being appended to name """
        self.client.force_login(self.test_teacher)

        response = self.client.post(
            reverse('quests:quest_copy', args=[self.quest.id]),
            data=self.valid_copy_form_data,
        )

        # Check that the new copied quest exists:
        self.assertTrue(Quest.objects.filter(name='Test Quest - COPY').exists())
        new_quest = Quest.objects.get(name='Test Quest - COPY')
        # if successful, should redirect to the new quest
        self.assertRedirects(response, new_quest.get_absolute_url())

        # Copied quests should set the original as a pre-requisite
        self.assertEqual(new_quest.prereqs().count(), 1)
        self.assertEqual(new_quest.prereqs().first().prereq_object, self.quest)

        # Copied quest should have tag
        self.assertEqual(new_quest.tags.count(), 1)

    def test_quest_copy__ta_get_initial_values(self):
        """A TA copying a quest sees the same copied initial form values as a teacher."""
        self.client.force_login(self.test_ta)
        get_response = self.assert200('quests:quest_copy', args=[self.quest.id])

        # Get the data from the form  (initial visit to the page)
        form_data = get_response.context['form'].initial

        # Quest name should have changed
        self.assertEqual(form_data['name'], 'Test Quest - COPY')
        # Tags should be the same as original
        self.assertEqual(list(form_data['tags'].values_list('name', flat=True)), ['tag'])
        # And by default form should have prereq set
        self.assertEqual(form_data['new_quest_prerequisite'], self.quest)
        # self.assertFalse(form_data['published']) ? When is this changed?

        # Also, TA's should not be able to set published, but it is by default
        # just make sure it is published, and then check again after form is posted

    def test_quest_copy__ta_post_forces_draft(self):
        """A TA's copied quest is forced unpublished with the TA set as editor."""
        self.client.force_login(self.test_ta)
        response = self.client.post(
            reverse('quests:quest_copy', args=[self.quest.id]),
            data=self.valid_copy_form_data,
        )

        # Check that the new copied quest exists:
        self.assertTrue(Quest.objects.filter(name='Test Quest - COPY').exists())
        new_quest = Quest.objects.get(name='Test Quest - COPY')

        # For TAs only, quest should be forced to not published
        self.assertFalse(new_quest.published)
        # and the TA should have been set as the editor
        self.assertEqual(new_quest.editor, self.test_ta)

        # Same tests as for Teacher:
        # if successful, should redirect to the new quest
        self.assertRedirects(response, new_quest.get_absolute_url())

        # Copied quests should set the original as a pre-requisite
        self.assertEqual(new_quest.prereqs().count(), 1)
        self.assertEqual(new_quest.prereqs().first().prereq_object, self.quest)

        # Copied quest should have tag
        self.assertEqual(new_quest.tags.count(), 1)

    def test_quest_copy__with_new_prereqs(self):
        """ When copying a quest should be able to set new prereqs """
        self.client.force_login(self.test_teacher)

        get_response = self.assert200('quests:quest_copy', args=[self.quest.id])

        # See above tests for explanation of this....(EXPLANATION REMOVED because above tests changed)
        form_data = get_response.context['form'].initial
        form_data = {k: "" if v is None else v for (k, v) in form_data.items()}
        form_data['icon'] = ""
        form_data['new_quest_prerequisite'] = baker.make(Quest, name="new-prereq-quest").id
        form_data['new_badge_prerequisite'] = baker.make('badges.Badge', name="new-prereq-badge").id

        response = self.client.post(
            reverse('quests:quest_copy', args=[self.quest.id]),
            data=form_data
        )
        copied_quest = Quest.objects.latest('datetime_created')
        self.assertRedirects(response, copied_quest.get_absolute_url())

        self.assertEqual(copied_quest.prereqs().count(), 2)
        self.assertIn("new-prereq-quest", str(copied_quest.prereqs()))
        self.assertIn("new-prereq-badge", str(copied_quest.prereqs()))

    def test_quest_copy__copies_submission_questions(self):
        """Copying a quest duplicates its submission questions onto the copy (issue #2161).
        Each question's fields — including marker_notes and the (shared) solution_file — are
        carried over, and the source quest keeps its own questions."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        from questions.models import Question

        # give the source quest a question of each type, in a specific order
        Question.objects.create(
            quest=self.quest, ordinal=1, type="short_answer", required=True,
            instructions="What is your name?", solution_text="Any name",
            marker_notes="Accept any non-empty name.",
        )
        Question.objects.create(
            quest=self.quest, ordinal=2, type="long_answer", required=False,
            instructions="Explain your reasoning.",
        )
        Question.objects.create(
            quest=self.quest, ordinal=3, type="file_upload", required=True,
            instructions="Attach your work.", allowed_file_type="image",
            solution_file=SimpleUploadedFile("solution.png", b"file_content", content_type="image/png"),
        )

        self.client.force_login(self.test_teacher)
        self.client.post(
            reverse('quests:quest_copy', args=[self.quest.id]),
            data=self.valid_copy_form_data,
        )
        copied_quest = Quest.objects.get(name='Test Quest - COPY')

        # the copy has the same questions, in the same order, with the same fields
        source = list(Question.objects.filter(quest=self.quest).order_by("ordinal"))
        copied = list(Question.objects.filter(quest=copied_quest).order_by("ordinal"))
        self.assertEqual(len(copied), 3)
        for src_q, copy_q in zip(source, copied):
            self.assertNotEqual(src_q.pk, copy_q.pk)  # a distinct row
            self.assertEqual(copy_q.ordinal, src_q.ordinal)
            self.assertEqual(copy_q.type, src_q.type)
            self.assertEqual(copy_q.required, src_q.required)
            self.assertEqual(copy_q.instructions, src_q.instructions)
            self.assertEqual(copy_q.solution_text, src_q.solution_text)
            self.assertEqual(copy_q.marker_notes, src_q.marker_notes)
            self.assertEqual(copy_q.allowed_file_type, src_q.allowed_file_type)
            # the copy references the same solution file as the source (not re-uploaded)
            self.assertEqual(copy_q.solution_file.name, src_q.solution_file.name)
        # the source quest still has exactly its own three questions
        self.assertEqual(Question.objects.filter(quest=self.quest).count(), 3)

    def test_quest_copy__questionless_quest_still_copies(self):
        """A quest with no submission questions copies as before — the clone step is a no-op."""
        from questions.models import Question

        self.client.force_login(self.test_teacher)
        response = self.client.post(
            reverse('quests:quest_copy', args=[self.quest.id]),
            data=self.valid_copy_form_data,
        )
        copied_quest = Quest.objects.get(name='Test Quest - COPY')
        self.assertRedirects(response, copied_quest.get_absolute_url())
        self.assertEqual(Question.objects.filter(quest=copied_quest).count(), 0)

    def test_quest_copy__question_failure_rolls_back_whole_copy(self):
        """If duplicating a question fails, the whole copy rolls back — no orphaned quest is
        left behind (the copy, its prereqs and its questions commit or roll back together)."""
        from django.core.exceptions import ValidationError
        from questions.models import Question

        Question.objects.create(
            quest=self.quest, ordinal=1, type="short_answer", required=True,
            instructions="What is your name?",
        )

        quests_before = Quest.objects.count()
        self.client.force_login(self.test_teacher)

        # force the second step (question duplication) to blow up
        with patch.object(Question, "full_clean", side_effect=ValidationError("boom")):
            with self.assertRaises(ValidationError):
                self.client.post(
                    reverse('quests:quest_copy', args=[self.quest.id]),
                    data=self.valid_copy_form_data,
                )

        # the transaction rolled back: no copied quest, and the quest count is unchanged
        self.assertFalse(Quest.objects.filter(name='Test Quest - COPY').exists())
        self.assertEqual(Quest.objects.count(), quests_before)


class HideQuestViewTests(ByteDeckTenantTestCase):
    """Tests hiding and unhiding a quest, which a student does from the quest's own page.

    Hidden quests are kept per student on their profile, so hiding one only affects the student
    who hid it.
    """

    @classmethod
    def setUpTestData(cls):
        """Create two students and a quest for them to hide."""
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.test_student = User.objects.create_user('test_student')
        cls.other_student = User.objects.create_user('other_student')
        cls.quest = baker.make(Quest)

    def test_hide__escapes_markup_in_the_quest_name(self):
        """A quest name carrying markup reaches the message as text, not as markup.

        Messages are rendered as HTML when they are built safely, so a name interpolated
        into one has to be escaped on the way in or it becomes part of the page (#2498).
        """
        self.quest.name = "<script>alert(1)</script>"
        self.quest.save()
        self.client.force_login(self.test_student)

        response = self.client.get(reverse('quests:hide', args=[self.quest.pk]), follow=True)

        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")

    def test_hide__keeps_the_messages_own_markup(self):
        """Escaping the name must not also escape the emphasis the message adds."""
        self.quest.name = "A Quest To Hide"
        self.quest.save()
        self.client.force_login(self.test_student)

        response = self.client.get(reverse('quests:hide', args=[self.quest.pk]), follow=True)

        self.assertContains(response, f'<strong><a href="{self.quest.get_absolute_url()}">A Quest To Hide</a></strong>')

    def test_hide__adds_the_quest_to_the_students_hidden_list(self):
        """Hiding a quest hides it for that student and sends them back to their quests page."""
        self.client.force_login(self.test_student)
        self.assertFalse(self.test_student.profile.is_quest_hidden(self.quest))

        response = self.assertRedirectsQuests('quests:hide', args=[self.quest.pk])

        self.test_student.profile.refresh_from_db()
        self.assertTrue(self.test_student.profile.is_quest_hidden(self.quest))
        self.assertWarningMessage(response)
        self.assertIn(
            f'<a href="{self.quest.get_absolute_url()}">{self.quest.name}</a></strong> has been added to your list of hidden quests.',
            self.get_message_list(response)[0].message,
        )

    def test_hide__leaves_the_quest_visible_to_other_students(self):
        """One student hiding a quest does not hide it for anyone else."""
        self.client.force_login(self.test_student)
        self.client.get(reverse('quests:hide', args=[self.quest.pk]))

        self.other_student.profile.refresh_from_db()
        self.assertFalse(self.other_student.profile.is_quest_hidden(self.quest))

    def test_unhide__removes_the_quest_from_the_students_hidden_list(self):
        """Unhiding a hidden quest restores it and sends the student to the all-available list."""
        self.test_student.profile.hide_quest(self.quest.pk)
        self.client.force_login(self.test_student)

        response = self.client.get(reverse('quests:unhide', args=[self.quest.pk]))

        self.assertRedirects(response, reverse('quests:available_all'))
        self.test_student.profile.refresh_from_db()
        self.assertFalse(self.test_student.profile.is_quest_hidden(self.quest))
        self.assertSuccessMessage(response)
        self.assertIn(
            f'<a href="{self.quest.get_absolute_url()}">{self.quest.name}</a></strong> has been removed from your list of hidden quests.',
            self.get_message_list(response)[0].message,
        )

    def test_hide__404_for_a_quest_that_does_not_exist(self):
        """A hide url for a missing quest is a 404 rather than an entry for a nonexistent quest."""
        self.client.force_login(self.test_student)

        self.assert404('quests:hide', args=[0])

        self.test_student.profile.refresh_from_db()
        self.assertEqual(self.test_student.profile.get_hidden_quests_as_list(), [])


    def test_hide__returns_to_the_tab_it_was_taken_on(self):
        """Hiding a quest from a tab leaves the student on that tab (#2859)."""
        self.client.force_login(self.test_student)
        tab = reverse('quests:completed')

        response = self.client.get(reverse('quests:hide', args=[self.quest.pk]), HTTP_REFERER=tab)

        self.assertRedirects(response, tab, fetch_redirect_response=False)

    def test_unhide__returns_to_the_page_it_was_taken_on(self):
        """Unhiding a quest leaves the student where they unhid it."""
        self.client.force_login(self.test_student)
        page = self.quest.get_absolute_url()

        response = self.client.get(reverse('quests:unhide', args=[self.quest.pk]), HTTP_REFERER=page)

        self.assertRedirects(response, page, fetch_redirect_response=False)


class FlagSubmissionViewTests(ByteDeckTenantTestCase):
    """Tests flagging a submission for follow up, and unflagging it again.

    Flagging records which teacher raised it, so the flag is attributable rather than anonymous
    on a deck with several teachers.
    """

    @classmethod
    def setUpTestData(cls):
        """Create two teachers, a student, and a submission for them to flag."""
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.other_teacher = User.objects.create_user('other_teacher', is_staff=True)
        cls.test_student = User.objects.create_user('test_student')

        cls.quest = baker.make(Quest)
        cls.submission = baker.make(
            QuestSubmission, user=cls.test_student, quest=cls.quest,
            semester=SiteConfig.get().active_semester,
        )

    def test_flag__records_which_teacher_raised_it(self):
        """Flagging stores the teacher who flagged it, not merely that a flag exists."""
        self.client.force_login(self.other_teacher)

        response = self.client.get(reverse('quests:flag', args=[self.submission.pk]))

        self.submission.refresh_from_db()
        self.assertEqual(self.submission.flagged_by, self.other_teacher)
        self.assertSuccessMessage(response)

    def test_flag__message_links_the_submission(self):
        """Flagging names the submission it flagged, linked to it, as unflagging does (#2808)."""
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:flag', args=[self.submission.pk]))

        self.assertEqual(
            self.get_message_list(response)[0].message,
            f'Submission <a href="{self.submission.get_absolute_url()}">{self.quest.name} by {self.test_student}</a> '
            'flagged for future follow up.',
        )

    def test_unflag__clears_the_flag_and_says_which_submission(self):
        """Unflagging clears the flag and reports the quest and student, so the right one is confirmed."""
        self.submission.flagged_by = self.test_teacher
        self.submission.save()
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:unflag', args=[self.submission.pk]))

        self.submission.refresh_from_db()
        self.assertIsNone(self.submission.flagged_by)
        self.assertSuccessMessage(response)
        message = self.get_message_list(response)[0].message
        self.assertIn(self.quest.name, message)
        self.assertIn(str(self.test_student), message)

    def test_flag__nonexistent_submission_is_a_404(self):
        """A flag url for a missing submission 404s rather than reporting a flag it did not set."""
        self.client.force_login(self.test_teacher)

        self.assert404('quests:flag', args=[0])
        self.assert404('quests:unflag', args=[0])


    def test_unflag__returns_to_the_tab_it_was_taken_on(self):
        """Unflagging on the Flagged tab leaves the teacher on the Flagged tab, not the first
        tab of Quest Approvals (#2859)."""
        self.submission.flagged_by = self.test_teacher
        self.submission.save()
        self.client.force_login(self.test_teacher)
        flagged_tab = reverse('quests:flagged')

        response = self.client.get(reverse('quests:unflag', args=[self.submission.pk]), HTTP_REFERER=flagged_tab)

        self.assertRedirects(response, flagged_tab, fetch_redirect_response=False)

    def test_flag__returns_to_the_page_it_was_taken_on(self):
        """Flagging leaves the teacher where they flagged it."""
        self.client.force_login(self.test_teacher)
        page = self.submission.get_absolute_url()

        response = self.client.get(reverse('quests:flag', args=[self.submission.pk]), HTTP_REFERER=page)

        self.assertRedirects(response, page, fetch_redirect_response=False)

    def test_unflag__goes_to_quest_approvals_without_a_page_on_this_site_to_return_to(self):
        """With no referring page, or one on another site, unflagging goes to Quest Approvals."""
        self.client.force_login(self.test_teacher)
        url = reverse('quests:unflag', args=[self.submission.pk])

        for referer in ({}, {'HTTP_REFERER': 'https://elsewhere.example/'}):
            with self.subTest(referer):
                response = self.client.get(url, **referer)
                self.assertRedirects(response, reverse('quests:approvals'), fetch_redirect_response=False)


class SkipQuestViewTests(ByteDeckTenantTestCase):
    """Tests skipping a quest, which approves it as a transfer: done, but worth no XP.

    Two urls reach the same code. `quests:skip` transfers a submission that already exists, and
    `quests:skip_for_quest` starts the quest first, so a teacher can transfer a quest the student
    never opened.
    """

    @classmethod
    def setUpTestData(cls):
        """Create a teacher, a transfer student, a regular student, and a quest worth XP."""
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.transfer_student = User.objects.create_user('transfer_student')
        cls.test_student = User.objects.create_user('test_student')

        cls.semester = SiteConfig.get().active_semester
        cls.quest = baker.make(Quest, xp=25)
        cls.submission = baker.make(
            QuestSubmission, user=cls.transfer_student, quest=cls.quest, semester=cls.semester,
        )

    def test_skip__get_is_rejected_and_leaves_the_submission_unapproved(self):
        """Skipping approves a submission outright, so it must not happen on a GET: a teacher
        following a link, or a page with an <img> pointing here, would otherwise approve a
        student's quest for them (#2383)."""
        self.client.force_login(self.test_teacher)

        self.assert405('quests:skip', args=[self.submission.pk])

        self.submission.refresh_from_db()
        self.assertFalse(self.submission.is_approved)

    def test_skip_for_quest__get_is_rejected_and_starts_nothing(self):
        """The same for the url that starts the quest before approving it: nothing is created."""
        self.client.force_login(self.test_teacher)

        self.assert405('quests:skip_for_quest', args=[self.quest.pk])

        self.assertFalse(QuestSubmission.objects.filter(user=self.test_teacher, quest=self.quest).exists())

    def test_skip__teacher_approves_the_submission_as_a_transfer(self):
        """A teacher skipping a submission marks it completed and approved, and back to the approvals queue."""
        self.client.force_login(self.test_teacher)

        response = self.client.post(reverse('quests:skip', args=[self.submission.pk]))

        self.assertRedirects(response, reverse('quests:approvals'), fetch_redirect_response=False)
        self.submission.refresh_from_db()
        self.assertTrue(self.submission.is_completed)
        self.assertTrue(self.submission.is_approved)
        self.assertSuccessMessage(response)

    def test_skip__returns_to_the_tab_it_was_taken_on(self):
        """A teacher skipping a submission from a Quest Approvals tab stays on that tab (#2859)."""
        self.client.force_login(self.test_teacher)
        in_progress_tab = reverse('quests:in_progress')

        response = self.client.post(reverse('quests:skip', args=[self.submission.pk]), HTTP_REFERER=in_progress_tab)

        self.assertRedirects(response, in_progress_tab, fetch_redirect_response=False)

    def test_skip__keeps_the_students_draft_comment(self):
        """Skipping leaves the student's unsubmitted draft comment on the submission (#2431).

        Completing a quest publishes the draft comment, which is why marking a submission
        completed clears it. Skipping publishes nothing, so clearing it would put the row beyond
        reach and empty the student's comment box, even though a transferred quest can still be
        commented on.
        """
        draft = Comment.objects.create_comment(
            user=self.transfer_student, path=self.submission.get_absolute_url(),
            text="half-written, not sent yet", target=None)
        self.submission.draft_comment = draft
        self.submission.save()
        self.client.force_login(self.test_teacher)

        self.client.post(reverse('quests:skip', args=[self.submission.pk]))

        self.submission.refresh_from_db()
        self.assertTrue(self.submission.is_approved)
        self.assertEqual(self.submission.draft_comment, draft)
        self.assertEqual(self.submission.draft_comment.text, "half-written, not sent yet")

    def test_skip__grants_the_student_no_xp(self):
        """The point of skipping: the quest is approved, but its XP is not added to the student's total."""
        self.client.force_login(self.test_teacher)
        xp_before = self.transfer_student.profile.xp_cached

        self.client.post(reverse('quests:skip', args=[self.submission.pk]))

        self.submission.refresh_from_db()
        self.assertTrue(self.submission.do_not_grant_xp)
        self.transfer_student.profile.refresh_from_db()
        self.assertEqual(self.transfer_student.profile.xp_cached, xp_before)

    def test_skip__student_still_earning_xp_cannot_skip_their_own_submission(self):
        """A student who is earning XP gets a 404, and their submission is left untouched.

        Skipping is otherwise a free approval, so it is limited to staff and to students marked
        as not earning XP.
        """
        self.client.force_login(self.transfer_student)

        self.assertEqual(self.client.post(reverse('quests:skip', args=[self.submission.pk])).status_code, 404)

        self.submission.refresh_from_db()
        self.assertFalse(self.submission.is_approved)

    def test_skip_for_quest__starts_the_quest_then_transfers_it(self):
        """Skipping a quest the student never started creates the submission and approves it as a transfer."""
        profile = self.test_student.profile
        profile.not_earning_xp = True
        profile.save()
        self.client.force_login(self.test_student)
        self.assertFalse(QuestSubmission.objects.filter(user=self.test_student, quest=self.quest).exists())

        response = self.client.post(reverse('quests:skip_for_quest', args=[self.quest.pk]))

        self.assertRedirects(response, reverse('quests:quests'), fetch_redirect_response=False)
        submission = QuestSubmission.objects.get(user=self.test_student, quest=self.quest)
        self.assertTrue(submission.is_approved)
        self.assertTrue(submission.do_not_grant_xp)

    def test_skip_for_quest__nonexistent_quest_is_a_404(self):
        """A skip url for a missing quest 404s rather than creating a submission for nothing."""
        self.client.force_login(self.test_teacher)

        self.assertEqual(self.client.post(reverse('quests:skip_for_quest', args=[0])).status_code, 404)

        self.assertFalse(QuestSubmission.objects.filter(user=self.test_teacher).exists())


class QuestListViewTest(ByteDeckTenantTestCase):
    """ Tests for:

        def quest_list(request, quest_id=None, submission_id=None, template="quest_manager/quests.html"):
    """

    @classmethod
    def setUpTestData(cls):
        """Create a teacher, a student, and a quest shared across the tests."""
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.test_student = User.objects.create_user('test_student')

        cls.quest1 = baker.make(Quest)

    def test_quest_list__quest_id_provided_to_view(self):
        """
        This test handles the view when accessed via:
        url(r'^list/(?P<quest_id>[0-9]+)/$', views.quest_list, name='quest_active'

        ... which is actually never used anywhere!

        """

        self.client.force_login(self.test_student)

        # access the view
        response = self.client.get(reverse('quests:quest_active', args=[self.quest1.id]))

        # should be on the available tab, since this quest is available (quest defaults make them available)
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].AVAILABLE)
        self.assertEqual(response.context['active_q_id'], self.quest1.id)

        # TODO: test the actual content properly with selenium?
        self.assertContains(response, 'id="available"')

        # quest isn't in there yet because they haven't joined a course
        # it should also be selected and the accordian expanded, but test that stuff with selenium?
        self.assertNotContains(response, f'id="heading-quest-{self.quest1.id}')
        self.assertContains(response, 'Join a Course')

        # put the student in a course in the active semester
        baker.make('courses.CourseStudent', user=self.test_student, semester=SiteConfig.get().active_semester)

        # access the view again
        response = self.client.get(reverse('quests:quest_active', args=[self.quest1.id]))
        # should now see the quest
        self.assertContains(response, f'id="heading-quest-{self.quest1.id}')

    def test_quest_list__default_order_is_sort_order_then_expired_then_name(self):
        """A quest tab comes up in the teacher's manual order, expired first, then by name (#2623).

        Each key earns its place: `sort_order` is the manual ordering a teacher sets on the
        quest form, so nothing may override it; expired quests are the ones needing attention,
        so they group ahead of the rest; and the name settles everything else, which is what
        makes the bulk of a deck read alphabetically since almost every quest is `sort_order` 0.

        Two of the names cut against the key that decides their place, so dropping that key
        reorders the list: "Aardvark" would lead on name alone, and its `sort_order` sends it
        last; "Zulu" would trail on name alone, and being expired brings it first. "Alpha" and
        "Bravo" tie on both of those, so the name is the only thing separating them.
        """
        Quest.objects.all().delete()
        baker.make(Quest, name="Aardvark", sort_order=9)
        baker.make(Quest, name="Zulu", date_expired=date(2020, 1, 1))  # in the past: expired
        baker.make(Quest, name="Bravo", date_expired=date(2030, 1, 1))  # in the future: not yet
        baker.make(Quest, name="Alpha")
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:quests'))

        self.assertEqual(
            [quest.name for quest in response.context['quests']], ["Zulu", "Alpha", "Bravo", "Aardvark"])
        # no single heading owns this order, so none of them claims to
        self.assertEqual(response.context['quest_sort_column'], '')
        self.assertFalse(response.context['quest_sort_descending'])

    def test_quest_list__a_chosen_sort_still_wins_over_the_default(self):
        """Clicking a column heading orders by it, so the default is only a starting point."""
        Quest.objects.all().delete()
        baker.make(Quest, name="Alpha", xp=30)
        baker.make(Quest, name="Bravo", xp=10)
        baker.make(Quest, name="Charlie", xp=20)
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:quests'), {'sort': 'xp'})

        self.assertEqual([quest.name for quest in response.context['quests']], ["Bravo", "Charlie", "Alpha"])
        self.assertEqual(response.context['quest_sort_column'], 'xp')

    def test_quest_list__student_sees_quests_available_outside_course(self):
        """A quest flagged available_outside_course appears for a student not in a course."""
        self.client.force_login(self.test_student)
        quest_avail_outside_course = baker.make(Quest, available_outside_course=True)
        response = self.client.get(reverse('quests:quest_active', args=[quest_avail_outside_course.id]))
        self.assertContains(response, f'id="heading-quest-{quest_avail_outside_course.id}')

    def test_quest_list__student_does_not_see_quick_reply_form(self):
        """Regression for #1886 / #1759: the student quick reply form (which
        404'd when resubmitting a returned quest) was removed. A returned
        submission must still render on the quests page, but without the inline
        quick reply form or its Re-Submit button — students resubmit via the
        detailed view instead."""
        self.client.force_login(self.test_student)

        # a returned submission (completed once, then sent back by a teacher):
        # is_completed is False but time_completed is set, so is_returned() is True.
        # Registered in the semester it names, or their in-progress tab is not scoped to it
        baker.make(
            'courses.CourseStudent', user=self.test_student, course=baker.make('courses.Course'),
            semester=SiteConfig.get().active_semester,
        )
        returned_sub = baker.make(
            QuestSubmission,
            user=self.test_student,
            quest=self.quest1,
            semester=SiteConfig.get().active_semester,
            is_completed=False,
            time_completed=timezone.now(),
        )
        self.assertTrue(returned_sub.is_returned())

        response = self.client.get(reverse('quests:inprogress'))

        # the returned submission is on the page ...
        self.assertContains(response, f'id="heading-submission-{returned_sub.id}"')
        # ... but the removed quick reply form and its button are not
        self.assertNotContains(response, f'quick_reply{returned_sub.id}')
        self.assertNotContains(response, 'Re-Submit Quest')

    def test_quest_list__show_hidden_button_visibility(self):
        """ Test of:
        url(r'^available/all/$', views.quest_list, name='available_all'),
        """
        self.client.force_login(self.test_student)
        response = self.client.get(reverse('quests:available'))
        # no hidden quests yet, so button should not appear
        self.assertNotContains(response, 'Show Hidden Quests')

        # hide a quest and try again
        self.test_student.profile.hide_quest(self.quest1.id)
        self.assertEqual(self.test_student.profile.hidden_quests, str(self.quest1.id))

        # button appears if:
        # {% if available_tab_active and remove_hidden and request.user.profile.hidden_quests and request.user.profile.has_current_course %}

        response = self.client.get(reverse('quests:available'))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].AVAILABLE)
        self.assertTrue(response.context['remove_hidden'])

        # Still not there though, because student doesn't have an active course
        self.assertNotContains(response, 'Show Hidden Quests')

        # put the student in a course in the active semester
        baker.make('courses.CourseStudent', user=self.test_student, semester=SiteConfig.get().active_semester)

        # button should be visible now
        response = self.client.get(reverse('quests:available'))
        self.assertContains(response, 'Show Hidden Quests')

        # and the quest shouldn't appear on the page:
        self.assertNotContains(response, f'id="heading-quest-{self.quest1.id}')

        # but it should appear when we view all quests
        response = self.client.get(reverse('quests:available_all'))
        self.assertContains(response, f'id="heading-quest-{self.quest1.id}')

        # and no button when already viewing hidden quests
        self.assertNotContains(response, 'Show Hidden Quests')

    def test_quest_list__available_ordering(self):
        """Parses for queryset used as context for "Available Quests" list and asserts equal to a
        manually ordered queryset.
        """

        # log in as teacher and access available quests view
        self.client.force_login(self.test_teacher)
        staff_response = self.client.get(reverse('quests:available'))

        # log in as student and access available quests view
        self.client.force_login(self.test_student)
        student_response = self.client.get(reverse('quests:available'))

        # get queryset from view context and order it as intended
        for response in [staff_response, student_response]:
            displayed_order = response.context['available_quests']

            # proper quest ordering is pulled directly from the parent model XPItem's "ordering" meta value
            intended_order = displayed_order.order_by(*XPItem._meta.ordering)

            # assert ordered view is unchanged from displayed view
            self.assertQuerySetEqual(displayed_order, intended_order)

    def test_quest_list__context_correct_tab_types(self):
        """ Checks each possible tab for student and teacher individually if it can be activated
        by accessing the tabs corresponding url
        """
        self.client.force_login(self.test_student)

        # available (student)
        response = self.client.get(reverse('quests:available'))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].AVAILABLE)
        self.assertContains(response, 'class="active"')

        # in progress
        response = self.client.get(reverse('quests:inprogress'))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].IN_PROGRESS)
        self.assertContains(response, 'class="active"')

        # completed
        response = self.client.get(reverse('quests:completed'))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].COMPLETED)
        self.assertContains(response, 'class="active"')

        # past
        # have to patch 'Profile' or else it wont affect user.profile.has_past_courses
        with patch.object(Profile, 'has_past_courses', new=True):
            response = self.client.get(reverse('quests:past'))

            self.assertTrue(response.context['request'].user.profile.has_past_courses)
            self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].PAST)
            self.assertContains(response, 'class="active"')

        self.client.force_login(self.test_teacher)

        # available (teacher)
        response = self.client.get(reverse('quests:available'))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].AVAILABLE)
        self.assertContains(response, 'class="active"')

        # draft
        response = self.client.get(reverse('quests:drafts'))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].DRAFT)
        self.assertContains(response, 'class="active"')

    def test_available_quest_list_ordering__expired_quests(self):
        """ Parses for queryset used as context for "Available Quests" list and asserts equal to intended order.
        Which is expired quests first then non expired after.
        expired quests should be sorted by date, then time.
        """
        # given hardcoded names to prevent baker randomly seeded names
        # also since we sort by name we can ensure the order of the expired quests
        expired_quest1 = baker.make(Quest, name="A", date_expired=datetime(2000, 1, 1).date)
        expired_quest2 = baker.make(Quest, name="B", date_expired=datetime(2000, 1, 2).date,
                                    time_expired=datetime(2000, 1, 1, 0).time())  # have to include y/m/d to get hour
        expired_quest3 = baker.make(Quest, name="C", date_expired=datetime(2000, 1, 2).date,
                                    time_expired=datetime(2000, 1, 1, 1).time())
        expired_ids = [expired_quest1.id, expired_quest2.id, expired_quest3.id]

        # only need to test for teacher since staff only has access to expired quests
        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:available'))

        # get the order displayed in 'quests:available'
        displayed_order = response.context['available_quests']

        # create the order we expect.
        intended_order = list(displayed_order.order_by(*XPItem._meta.ordering).values_list('id', flat=True))
        [intended_order.remove(id_) for id_ in expired_ids]  # remove the expired ids
        intended_order = expired_ids + intended_order  # add them back in the order we expect

        displayed_order = list(displayed_order.values_list('id', flat=True))

        self.assertListEqual(intended_order, displayed_order)


class CategoryViewTests(ByteDeckTenantTestCase):

    @classmethod
    def setUpTestData(cls):
        """Create a teacher and a student shared across the tests."""
        # need a teacher before students can be created or the profile creation will fail when trying to notify
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.test_student1 = User.objects.create_user('test_student')

        # cls.category = baker.make('quests_manager.category', name="testcat")

    def test_all_category_pages__anonymous_redirected_to_login(self):
        ''' If not logged in then all views should redirect to home page '''

        self.assertRedirectsLogin('quests:categories')
        self.assertRedirectsLogin('quests:category_detail', kwargs={"pk": 1})
        self.assertRedirectsLogin('quests:category_create')
        self.assertRedirectsLogin('quests:category_update', args=[1])
        self.assertRedirectsLogin('quests:category_delete', args=[1])

    def test_all_category_pages__student_access_codes(self):
        ''' If not logged in then all views should redirect to 403'''
        self.client.force_login(self.test_student1)

        # Staff access only
        self.assert403('quests:categories')
        self.assert403('quests:category_create')
        self.assert403('quests:category_update', args=[1])
        self.assert403('quests:category_delete', args=[1])

        # Student access
        self.assert200('quests:category_detail', kwargs={"pk": 1})

    def test_all_category_pages__staff_access_codes(self):
        ''' If not logged in then all views should redirect to home page or admin login '''
        self.client.force_login(self.test_teacher)

        # Staff access only
        self.assert200('quests:categories')

    def test_CategoryList_view__staff_can_view(self):
        """ Admin should be able to view course list """
        self.client.force_login(self.test_teacher)
        self.assert200('quests:categories')

    def test_CategoryDetail_view__student_vs_admin_visibility(self):
        """ Admin and students should be able to view course details

        Students accessing the category detail view should only see active quests
        Admin should see every quest assigned to the campaign
        """

        # campaign with published and unpublished quest created to test visibility for Admin and Student
        view_test_campaign = baker.make(Category)
        baker.make(Quest, published=True, campaign=view_test_campaign)
        baker.make(Quest, published=False, campaign=view_test_campaign)

        # Admin should be able to access view
        self.client.force_login(self.test_teacher)
        response = self.assert200('quests:category_detail', kwargs={"pk": view_test_campaign.pk})

        # Admin should be able to see every quest assigned to the viewed campaign
        displayed_quests = response.context["category_displayed_quests"]
        intended_quests = Quest.objects.filter(campaign=view_test_campaign)
        self.assertQuerySetEqual(displayed_quests, intended_quests, ordered=False)

        # Students should be able to access view
        self.client.force_login(self.test_student1)
        response = self.assert200('quests:category_detail', kwargs={"pk": view_test_campaign.pk})

        # Students should only be able to see active quests assigned to the viewed campaign
        displayed_quests = response.context["category_displayed_quests"]
        intended_quests = Quest.objects.get_active().filter(campaign=view_test_campaign)
        self.assertQuerySetEqual(displayed_quests, intended_quests, ordered=False)

    def test_CategoryDetail_view__query_count_flat_as_quests_grow(self):
        """The campaign detail page prefetches tags and annotates is_expired, so
        its query count does not grow with the number of quests in the campaign
        (the template reads tags and calls quest.expired() for every quest)."""
        self.client.force_login(self.test_teacher)
        campaign = baker.make(Category)
        url = reverse('quests:category_detail', kwargs={"pk": campaign.pk})

        def make_quests(n):
            for _ in range(n):
                quest = baker.make(Quest, campaign=campaign)
                quest.tags.add("shared-tag")

        make_quests(2)
        self.client.get(url)  # warm per-request caches (SiteConfig, content types)
        with CaptureQueriesContext(connection) as few_queries:
            self.client.get(url)

        make_quests(4)  # 6 quests total
        with CaptureQueriesContext(connection) as many_queries:
            self.client.get(url)

        # without the prefetch + annotation each extra quest adds several queries
        self.assertEqual(len(many_queries.captured_queries), len(few_queries.captured_queries))

    def _enable_competencies(self):
        """Turn the deck's competencies feature on."""
        config = SiteConfig.get()
        config.enable_competencies = True
        config.full_clean()
        config.save()

    def test_CategoryDetail_view__lists_each_quests_competencies(self):
        """With competencies on, the campaign's quest list has a Competencies column beside the tags,
        naming each quest's active competencies; a deactivated one isn't listed, as it isn't on the
        quest's own page (#2993)."""
        self._enable_competencies()
        campaign = baker.make(Category)
        quest = baker.make(Quest, campaign=campaign)
        active = baker.make(Competency, name="Collaborate with peers", course="Core", category="Communication")
        retired = baker.make(Competency, name="Retired standard", active=False)
        baker.make(QuestCompetency, quest=quest, competency=active)
        baker.make(QuestCompetency, quest=quest, competency=retired)

        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:category_detail', kwargs={"pk": campaign.pk}))

        self.assertContains(response, 'data-field="competencies"')
        self.assertContains(response, 'title="Core: Communication: Collaborate with peers">Collaborate with peers<')
        self.assertNotContains(response, "Retired standard")

    def test_CategoryDetail_view__no_competencies_column_while_competencies_are_off(self):
        """A deck without competencies gets no Competencies column (#2993)."""
        campaign = baker.make(Category)
        baker.make(Quest, campaign=campaign)

        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:category_detail', kwargs={"pk": campaign.pk}))

        self.assertNotContains(response, 'data-field="competencies"')

    def test_CategoryDetail_view__competencies_column_query_count_flat_as_quests_grow(self):
        """The quests' competencies are fetched together, so the Competencies column doesn't cost a
        query per quest (#2993)."""
        self._enable_competencies()
        self.client.force_login(self.test_teacher)
        campaign = baker.make(Category)
        competency = baker.make(Competency)
        url = reverse('quests:category_detail', kwargs={"pk": campaign.pk})

        def make_quests(n):
            for _ in range(n):
                baker.make(QuestCompetency, quest=baker.make(Quest, campaign=campaign), competency=competency)

        make_quests(2)
        self.client.get(url)  # warm per-request caches (SiteConfig, content types)
        with CaptureQueriesContext(connection) as few_queries:
            self.client.get(url)

        make_quests(4)
        with CaptureQueriesContext(connection) as many_queries:
            self.client.get(url)

        self.assertEqual(len(many_queries.captured_queries), len(few_queries.captured_queries))

    def test_CategoryDetail_view__displays_published_status_when_false(self):
        """The Campaign Info panel must display "Published: False" for an unpublished
        campaign. Regression test for the `{% firstof %}` template tag swallowing
        falsy values, which left the "Published:" line blank when the campaign
        was unpublished.
        """
        campaign = baker.make(Category, published=False)

        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:category_detail', kwargs={"pk": campaign.pk}))
        self.assertContains(response, "Published: False")

    def test_CategoryDetail_view__displays_published_status_when_true(self):
        """The Campaign Info panel must display "Published: True" for a published campaign."""
        campaign = baker.make(Category, published=True)

        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:category_detail', kwargs={"pk": campaign.pk}))
        self.assertContains(response, "Published: True")

    def test_CategoryCreate_view__staff_can_create(self):
        """ Admin should be able to create a course """
        self.client.force_login(self.test_teacher)
        data = {
            'title': 'New category',
            'published': True,
        }
        response = self.client.post(reverse('quests:category_create'), data=data)
        self.assertRedirects(response, reverse('quests:categories'))

        course = Category.objects.get(title=data['title'])
        self.assertEqual(course.title, data['title'])

    def test_CategoryUpdate_view__staff_can_update(self):
        """ Admin should be able to update a course. Saving returns to the campaign's
        detail view (the page the edit was started from), not the campaigns list
        (issue #1931). """
        self.client.force_login(self.test_teacher)
        data = {
            'title': 'My Updated Title',
            'published': False,
        }
        response = self.client.post(reverse('quests:category_update', args=[1]), data=data)
        self.assertRedirects(response, reverse('quests:category_detail', args=[1]))
        course = Category.objects.get(id=1)
        self.assertEqual(course.title, data['title'])
        self.assertEqual(course.published, data['published'])

    def test_CategoryUpdate_view__offers_no_map_order_field(self):
        """The campaign form no longer offers map_order (#2675).

        Quest maps are laid out by dagre alone now, so a teacher setting a map order would be
        adjusting something nothing reads. Posting one is ignored rather than saved.
        """
        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:category_update', args=[1]))
        self.assertNotContains(response, 'name="map_order"')

        # Start from a non-zero order, so "unchanged" is a real claim rather than the field's
        # default reading back.
        Category.objects.filter(id=1).update(map_order=7)
        response = self.client.post(
            reverse('quests:category_update', args=[1]),
            data={'title': 'Ordered Campaign', 'published': True, 'map_order': 5},
        )
        # Check the save actually went through before reading anything off it: a rejected form
        # would leave map_order alone too, and pass this test for the wrong reason.
        self.assertRedirects(response, reverse('quests:category_detail', args=[1]))
        category = Category.objects.get(id=1)
        self.assertEqual(category.title, 'Ordered Campaign')
        self.assertEqual(category.map_order, 7)

    def test_CategoryUpdate_view__cancel_button_returns_to_detail(self):
        """The cancel button on the campaign update form must link back to the
        campaign's detail view, not the campaigns list (issue #1931)."""
        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:category_update', args=[1]))
        self.assertContains(response, f'href="{reverse("quests:category_detail", args=[1])}"')

    def test_CategoryCreate_view__cancel_button_returns_to_list(self):
        """The cancel button on the campaign create form must link back to the
        campaigns list, since a new campaign has no detail view to return to."""
        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:category_create'))
        self.assertContains(response, f'href="{reverse("quests:categories")}"')

    def test_CategoryDelete_view__blocked_when_published_quests(self):
        """
        Staff should be able to delete a campaign *only* if it has no published quests.

        This test covers three cases:
        1. Deleting a campaign with no associated quests (should succeed).
        2. Attempting to delete a campaign that contains published quests
        (should fail and not remove the campaign from the database).
        3. Race condition: User loads delete page when quests are unpublished,
        but they get published before submission (should still block deletion).
        """
        self.client.force_login(self.test_teacher)

        # 1. Create and delete an empty campaign (should succeed)
        empty_campaign = Category.objects.create(title="Temporary Campaign", published=True)
        empty_campaign.full_clean()
        empty_campaign.save()

        before_delete_count = Category.objects.count()
        response = self.client.post(reverse('quests:category_delete', args=[empty_campaign.id]))
        after_delete_count = Category.objects.count()
        self.assertRedirects(response, reverse('quests:categories'))
        self.assertEqual(before_delete_count - 1, after_delete_count)

        # 2. Attempt to delete a campaign with published quests (should fail to delete)
        orientation = Category.objects.filter(title="Orientation").first()
        self.assertIsNotNone(orientation)

        # Confirm that the campaign actually has published quests
        published_quests = Quest.objects.filter(campaign=orientation, published=True)
        self.assertGreater(published_quests.count(), 0)

        # This POST should NOT delete the campaign
        before = Category.objects.count()
        response = self.client.post(reverse('quests:category_delete', args=[orientation.id]))
        after = Category.objects.count()
        self.assertEqual(before, after)

        # Also check that the delete button is disabled in the template
        response = self.client.get(reverse('quests:category_delete', args=[orientation.id]))
        self.assertContains(response, 'type="submit"', status_code=200)
        self.assertContains(response, 'disabled')
        self.assertContains(
            response,
            "Can't delete a campaign that has published quests; you must unpublish or delete all quests in the campaign first",
        )

        # 3. Simulate race condition: quest is unpublished when page loads, then gets published
        race_campaign = Category.objects.create(title="Race Condition Campaign", published=True)
        race_campaign.full_clean()
        race_campaign.save()

        quest = Quest.objects.create(
            name="Unpublished Quest",
            campaign=race_campaign,
            published=False,
        )
        quest.full_clean()
        quest.save()

        # Load the delete page while the quest is unpublished (button would be enabled)
        response = self.client.get(reverse("quests:category_delete", args=[race_campaign.id]))
        self.assertContains(response, 'type="submit"')
        self.assertNotContains(response, 'disabled')

        # Simulate the quest being published before form submission
        quest.published = True
        quest.full_clean()
        quest.save()

        # Now submit the form (should be blocked server-side)
        before = Category.objects.count()
        response = self.client.post(reverse("quests:category_delete", args=[race_campaign.id]), follow=True)
        after = Category.objects.count()

        self.assertEqual(before, after)
        self.assertTrue(Category.objects.filter(id=race_campaign.id).exists())
        # The apostrophe is left out of the needle: messages are escaped now, so it arrives
        # as an entity. What is asserted is the part that identifies the message.
        self.assertContains(
            response,
            "delete this campaign because it contains published quests",
        )

    def test_CategoryPublish_view__publishes_campaign_and_quests(self):
        """
        Test CategoryPublish end-to-end:
        - Staff can see the "Publish Campaign and all its Quests" button on an unpublished campaign.
        - Posting to the publish URL as staff sets published=True on the campaign and all related quests,
            and redirects back to the campaign's detail view (issue #1931).
        - After publishing, the button is no longer shown to staff.
        - Non-staff POST to the publish URL is forbidden (403) and does not change publish states.
        """
        campaign = baker.make(Category, published=False)
        quest_1 = baker.make(Quest, campaign=campaign, published=False)
        quest_2 = baker.make(Quest, campaign=campaign, published=False)
        archived_quest = baker.make(Quest, campaign=campaign, archived=True, published=False)

        # Login as staff (should see the publish button on the unpublished campaign)
        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:category_detail', args=[campaign.id]))
        self.assertContains(response, '<button type="submit" class="btn btn-success"')
        self.assertIn('Publish Campaign and all its Quests', response.content.decode())

        publish_url = reverse('quests:category_publish', args=[campaign.id])
        response = self.client.post(publish_url)

        # Should redirect back to the campaign's detail view after successful publish
        self.assertRedirects(response, reverse('quests:category_detail', args=[campaign.id]))

        campaign.refresh_from_db()
        quest_1.refresh_from_db()
        quest_2.refresh_from_db()
        archived_quest.refresh_from_db()
        self.assertTrue(campaign.published)
        self.assertTrue(quest_1.published)
        self.assertTrue(quest_2.published)
        self.assertFalse(archived_quest.published)

        # After publishing, the publish button should no longer appear for staff
        response = self.client.get(reverse('quests:category_detail', args=[campaign.id]))
        self.assertNotContains(response, '<button type="submit" class="btn btn-success"')

        campaign.published = False
        quest_1.published = False
        quest_2.published = False
        campaign.full_clean()
        campaign.save()
        quest_1.full_clean()
        quest_1.save()
        quest_2.full_clean()
        quest_2.save()

        # Non-staff POST to publish URL should be forbidden
        self.client.force_login(self.test_student1)
        response = self.client.post(publish_url)
        self.assertEqual(response.status_code, 403)

        # Confirm campaign and quests remain unpublished (no unauthorized publish)
        campaign.refresh_from_db()
        quest_1.refresh_from_db()
        quest_2.refresh_from_db()
        self.assertFalse(campaign.published)
        self.assertFalse(quest_1.published)
        self.assertFalse(quest_2.published)
        self.assertFalse(archived_quest.published)

    def test_CategoryPublish_view__redirects_to_next_url(self):
        """Publishing with a safe `next` parameter (e.g. from the campaigns list view)
        must redirect back to that page instead of the campaign's detail view (issue #1931).
        """
        campaign = baker.make(Category, published=False)
        self.client.force_login(self.test_teacher)

        next_url = reverse('quests:categories_inactive')
        response = self.client.post(
            reverse('quests:category_publish', args=[campaign.id]), data={'next': next_url})
        self.assertRedirects(response, next_url)

    def test_CategoryPublish_view__ignores_unsafe_next_url(self):
        """A `next` parameter pointing off-site must be ignored (open redirect protection),
        falling back to the campaign's detail view.
        """
        campaign = baker.make(Category, published=False)
        self.client.force_login(self.test_teacher)

        response = self.client.post(
            reverse('quests:category_publish', args=[campaign.id]),
            data={'next': 'https://evil.example.com/'})
        self.assertRedirects(response, reverse('quests:category_detail', args=[campaign.id]))

    def test_CategoryPublish_view__ignores_http_next_url_on_secure_request(self):
        """A `next` parameter that would downgrade a secure (https) request to plain
        http must be ignored, falling back to the campaign's detail view.
        """
        campaign = baker.make(Category, published=False)
        self.client.force_login(self.test_teacher)

        response = self.client.post(
            reverse('quests:category_publish', args=[campaign.id]),
            data={'next': 'http://testserver/quests/campaigns/inactive/'},
            secure=True)
        self.assertRedirects(response, reverse('quests:category_detail', args=[campaign.id]))

    def test_CategoryList_view__publish_button_on_inactive_tab(self):
        """The inactive campaigns list must show the publish button for unpublished
        campaigns, with a hidden `next` field returning to the list after publishing;
        the available tab (published campaigns) must not show the button (issue #1931).
        """
        unpublished_campaign = baker.make(Category, published=False)
        published_campaign = baker.make(Category, published=True)
        self.client.force_login(self.test_teacher)

        inactive_url = reverse('quests:categories_inactive')
        response = self.client.get(inactive_url)
        self.assertContains(response, reverse('quests:category_publish', args=[unpublished_campaign.id]))
        self.assertContains(response, f'name="next" value="{inactive_url}"')

        response = self.client.get(reverse('quests:categories'))
        self.assertNotContains(response, reverse('quests:category_publish', args=[published_campaign.id]))

    def test_CategoryList_view__lists_campaigns_in_alphabetical_order(self):
        """The campaign list comes up sorted by title (#2624).

        The list annotates a quest count and an XP sum, and an aggregate annotation groups the
        query, for which Django emits no ORDER BY at all: `Category.Meta.ordering` is dropped
        and the database returns the rows however it finds them. These are created in an order
        that is not alphabetical, so a queryset that lost its ordering fails this.
        """
        for title in ("Zebra Robotics", "Intro to Python", "Animation", "Music Production"):
            baker.make(Category, title=title, published=True)
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:categories'))

        titles = [campaign.title for campaign in response.context['object_list']]
        self.assertEqual(titles, sorted(titles))

    def test_CategoryList_view__loads_the_bootstrap_table_stylesheet(self):
        """The campaigns page keeps the stylesheet its table is styled by (#2624).

        The page used to blank the `head` block it inherits, which is where
        `quest_manager/base.html` loads bootstrap-table's CSS. Without it the headings carry
        the sortable classes but nothing draws the arrow or reserves room for it, so the table
        offered a sort with no way to see which column it was on.
        """
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:categories'))

        self.assertContains(response, 'bootstrap-table-1.20.2.min.css')

    def test_CategoryList_view__table_names_the_column_it_is_sorted_by(self):
        """The campaigns table declares its default sort, so a heading shows the arrow (#2624)."""
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:categories'))

        self.assertContains(response, "data-sort-name='title'")
        self.assertContains(response, "data-sort-order='asc'")

    def test_CategoryList_view__shows_the_decks_own_campaign_actions(self):
        """The deck's campaign list offers the local actions (details, edit, delete), not the
        Library's import action, and doesn't carry the Library's introductory blurb.

        This page and the Library's campaign list share
        `quest_manager/tab_campaigns_list.html`, which tells them apart by the
        `is_library_view` context flag, so this guards the flag being set here (issue #2380).
        """
        campaign = baker.make(Category, published=True)
        baker.make(Quest, campaign=campaign, published=True)
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse('quests:categories'))

        self.assertFalse(response.context['is_library_view'])
        self.assertContains(response, reverse('quests:category_update', args=[campaign.id]))
        self.assertContains(response, 'Edit this campaign')
        # the Library's import action and its blurb belong to the Library's copy of this table
        self.assertNotContains(response, 'Import this Campaign into your Deck')
        self.assertNotContains(response, 'EXPERIMENTAL!')

    def test_CategoryList_view__export_button_follows_export_permission(self):
        """The campaign list renders each campaign's Library export button only for a user
        who may export.

        The campaign table asks the `can_export_to_library` tag itself (issue #2536),
        and this guards the table's copy of the button.
        """
        campaign = baker.make(Category, published=True)
        baker.make(Quest, campaign=campaign, published=True)
        self.client.force_login(self.test_teacher)

        site_config = SiteConfig.get()
        site_config.allow_staff_export = True
        site_config.enable_shared_library = True
        site_config.full_clean()
        site_config.save()

        response = self.client.get(reverse('quests:categories'))
        self.assertContains(response, 'Export this Campaign to the Library')

        # with the Shared Library off nobody may export, so the button goes away
        site_config.enable_shared_library = False
        site_config.full_clean()
        site_config.save()

        response = self.client.get(reverse('quests:categories'))
        self.assertNotContains(response, 'Export this Campaign to the Library')

    def test_CategoryDetail_view__export_button_follows_export_permission(self):
        """The campaign detail page renders its Library export button only for a user who
        may export, via the same `can_export_to_library` tag as the campaign list (issue #2536)."""
        campaign = baker.make(Category, published=True)
        baker.make(Quest, campaign=campaign, published=True)
        self.client.force_login(self.test_teacher)

        site_config = SiteConfig.get()
        site_config.allow_staff_export = True
        site_config.enable_shared_library = True
        site_config.full_clean()
        site_config.save()

        response = self.client.get(reverse('quests:category_detail', args=[campaign.id]))
        self.assertContains(response, 'Export this Campaign to the Library')

        # with the Shared Library off nobody may export, so the button goes away
        site_config.enable_shared_library = False
        site_config.full_clean()
        site_config.save()

        response = self.client.get(reverse('quests:category_detail', args=[campaign.id]))
        self.assertNotContains(response, 'Export this Campaign to the Library')

    def test_CategoryDetail_view__staff_see_unpublished_quests_of_unpublished_campaign(self):
        """Staff must see a campaign's unpublished quests on the campaign detail page
        regardless of whether the campaign itself is published; only archived quests
        are hidden. Guards the staff quest list of inactive campaigns (issue #1931).
        """
        campaign = baker.make(Category, published=False)
        published_quest = baker.make(Quest, campaign=campaign, published=True)
        unpublished_quest = baker.make(Quest, campaign=campaign, published=False)
        archived_quest = baker.make(Quest, campaign=campaign, published=False, archived=True)

        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse('quests:category_detail', args=[campaign.id]))

        displayed_quests = list(response.context['category_displayed_quests'])
        self.assertIn(published_quest, displayed_quests)
        self.assertIn(unpublished_quest, displayed_quests)
        self.assertNotIn(archived_quest, displayed_quests)


    def test_CategoryPublish__message_links_to_the_published_campaign(self):
        """The publish message names the campaign as a working link.

        Messages are escaped by default (#2498), so this one has to build its anchor
        safely to still arrive as a link rather than as literal tags.
        """
        campaign = baker.make(Category, title='Robotics', published=False)
        baker.make(Quest, campaign=campaign, published=False)
        self.client.force_login(self.test_teacher)

        response = self.client.post(reverse('quests:category_publish', args=[campaign.id]), follow=True)

        self.assertContains(response, f'<a href="{campaign.get_absolute_url()}">Robotics</a>')

    def test_CategoryPublish__escapes_markup_in_the_campaigns_title(self):
        """A campaign whose title contains markup is named as text in the publish message (#2498)."""
        campaign = baker.make(Category, title='Robotics <script>alert(1)</script>', published=False)
        baker.make(Quest, campaign=campaign, published=False)
        self.client.force_login(self.test_teacher)

        response = self.client.post(reverse('quests:category_publish', args=[campaign.id]), follow=True)

        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertNotContains(response, '<script>alert(1)</script>')


class AjaxSubmissionCountTest(ByteDeckTenantTestCase):
    """ Tests for:
    def ajax_submission_count(request, quest_id=None)

    via

    url(r'^ajax/$', views.ajax_submission_count, name='ajax_submission_count'),
    """

    @classmethod
    def setUpTestData(cls):
        """Create a student, a teacher, a quest, and enroll the student in the teacher's block."""
        cls.test_student = User.objects.create_user('test_student')
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.quest = baker.make(Quest, name="Test Quest")
        # put the student in a course in the active semester
        teacher_block = baker.make('courses.Block', current_teacher=cls.test_teacher)
        baker.make('courses.CourseStudent', block=teacher_block,
                   user=cls.test_student, semester=SiteConfig.get().active_semester)

    def test_ajax_submission_count__get_returns_403(self):
        """ This view is only accessible by an ajax POST request """
        self.client.force_login(self.test_teacher)
        self.assert403('quests:ajax_submission_count')

    def test_ajax_submission_count__non_ajax_post_returns_403(self):
        """ This view is only accessible by an ajax POST request """
        self.client.force_login(self.test_teacher)
        response = self.client.post(
            reverse('quests:ajax_submission_count')
        )
        self.assertEqual(response.status_code, 403)

    def test_ajax_submission_count__ajax_get_returns_404(self):
        """An ajax GET (rather than POST) to this view returns 404."""
        self.client.force_login(self.test_teacher)
        response = self.client.get(
            reverse('quests:ajax_submission_count'),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_submission_count__student_access_granted(self):
        """ The current behavior is that students can access the view.
        This test acknowledges that behavior."""
        self.client.force_login(self.test_student)
        response = self.client.post(
            reverse('quests:ajax_submission_count'),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)

    def test_ajax_submission_count__returns_json(self):
        """An ajax POST returns a JsonResponse with a 200 status."""
        self.client.force_login(self.test_teacher)
        response = self.client.post(
            reverse('quests:ajax_submission_count'),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)

        self.assertEqual(type(response), JsonResponse)

    def test_ajax_submission_count__returns_correct_count(self):
        """ Should return the number of pending submissions for the quest"""
        self.client.force_login(self.test_teacher)
        # Only submissions that are "completed" but not "approved" should be counted.
        # A user can have at most one *in-progress* submission per quest/semester
        # (issue #1345), so the in-progress "distractor" rows (which must NOT be
        # counted) each use a distinct quest; the counted/approved rows stay on
        # self.quest.
        active = SiteConfig.get().active_semester
        common = {"user": self.test_student, "semester": active}
        # completed but not approved -> counted (2)
        baker.make(QuestSubmission, quest=self.quest, is_completed=True, is_approved=False, **common)
        baker.make(QuestSubmission, quest=self.quest, is_completed=True, is_approved=False, **common)
        # completed and approved -> not counted
        baker.make(QuestSubmission, quest=self.quest, is_completed=True, is_approved=True, **common)
        # in-progress (not completed) -> not counted; distinct quests to respect the constraint
        baker.make(QuestSubmission, quest=baker.make(Quest), is_completed=False, is_approved=False, **common)
        baker.make(QuestSubmission, quest=baker.make(Quest), is_completed=False, is_approved=False, **common)
        baker.make(QuestSubmission, quest=baker.make(Quest), is_completed=False, is_approved=True, **common)

        response = self.client.post(
            reverse('quests:ajax_submission_count'),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.json()['count'], 2)


class AjaxQuestInfoTest(ByteDeckTenantTestCase):

    """Tests for:
    def ajax_quest_info(request, quest_id=None)

    via

    url(r'^ajax_quest_info/(?P<quest_id>[0-9]+)/$', views.ajax_quest_info, name='ajax_quest_info'),
    url(r'^ajax_quest_info/$', views.ajax_quest_info, name='ajax_quest_root'),
    url(r'^ajax_quest_info/$', views.ajax_quest_info, name='ajax_quest_all'),
    """

    @classmethod
    def setUpTestData(cls):
        """Create a student, a quest, and a teacher shared across the tests."""
        cls.test_student = User.objects.create_user('test_student')
        cls.quest = baker.make(Quest)
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)

    def setUp(self):
        """Set up a tenant-aware test client and log in the student."""
        self.client.force_login(self.test_student)

    def test_ajax_quest_info__get_returns_403(self):
        """ This view is only accessible by an ajax POST request """
        self.assert403('quests:ajax_quest_info', args=[self.quest.id])

    def test_ajax_quest_info__non_ajax_post_returns_403(self):
        """ This view is only accessible by an ajax POST request """
        response = self.client.post(
            reverse('quests:ajax_quest_info', args=[self.quest.id])
        )
        self.assertEqual(response.status_code, 403)

    def test_ajax_quest_info__ajax_get_returns_404(self):
        """ This view is only accessible by an ajax POST request """
        response = self.client.get(
            reverse('quests:ajax_quest_info', args=[self.quest.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_quest_info__returns_json(self):
        """An ajax POST with a quest id returns a JsonResponse with a 200 status."""
        response = self.client.post(
            reverse('quests:ajax_quest_info', args=[self.quest.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)

        self.assertEqual(type(response), JsonResponse)

    def test_ajax_quest_info__no_quest_id_returns_404(self):
        """An ajax POST without a quest id is rejected (404) rather than rendering every quest.

        The accordion UI always requests one quest by id; the "all quests" branch was an unbounded
        per-request memory hog with no staff gate that any logged-in user could POST directly
        (issue #2081), so it now 404s like the view's other invalid requests.
        """
        response = self.client.post(
            reverse('quests:ajax_quest_all'),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_quest_info__can_export_student_false(self):
        """
        Students should never see can_export=True in the rendered preview.
        """
        response = self.client.post(
            reverse('quests:ajax_quest_info', args=[self.quest.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)

        data = response.json()
        html = data['quest_info_html']
        # The export button is rendered only if can_export=True
        self.assertNotIn('id="export-quest"', html)

    def test_ajax_quest_info__can_export_staff_true(self):
        """
        Staff should see can_export=True if allowed by site config and schema is not library.
        """
        site_config = SiteConfig.get()
        site_config.allow_staff_export = True
        site_config.enable_shared_library = True
        site_config.full_clean()
        site_config.save()
        self.client.force_login(self.test_teacher)

        response = self.client.post(
            reverse('quests:ajax_quest_info', args=[self.quest.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )

        data = response.json()
        html = data['quest_info_html']
        # There should be something in the HTML rendered only if can_export=True
        self.assertIn('title="Export this quest to the Library"', html)

    def test_ajax_quest_info__can_export_false_on_library_schema(self):
        """
        When on the Library, should not be able to export to the Library
        """
        self.client.force_login(self.test_teacher)

        with library_schema_context():
            response = self.client.post(
                reverse('quests:ajax_quest_info', args=[self.quest.id]),
                content_type='application/json',
                HTTP_X_REQUESTED_WITH='XMLHttpRequest'
            )
            data = response.json()
            html = data['quest_info_html']
            self.assertNotIn('id="export-quest"', html)


class AjaxApprovalInfoTest(ByteDeckTenantTestCase):
    """Tests for:
    def ajax_approval_info(request, submission_id=None)

    via

    url(r'^ajax_approval_info/$', views.ajax_approval_info, name='ajax_approval_root'),
    url(r'^ajax_approval_info/(?P<submission_id>[0-9]+)/$', views.ajax_approval_info, name='ajax_approval_info'),
    """

    INSTRUCTOR_NOTES = "Marking key: accept any answer mentioning recursion."

    @classmethod
    def setUpTestData(cls):
        """Create a teacher, two students, and a submission belonging to one of them.

        The quest carries recognisable instructor notes so the tests can assert on the
        staff-only content the rendered template exposes, not just on a status code.
        """
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.test_student = User.objects.create_user('test_student')
        cls.another_student = User.objects.create_user('another_student')
        cls.quest = baker.make(Quest, instructor_notes=cls.INSTRUCTOR_NOTES)
        cls.submission = baker.make(QuestSubmission, user=cls.test_student, quest=cls.quest)

    def test_ajax_approval_info__get_returns_403(self):
        """ This view is only accessible by an ajax POST request """
        self.client.force_login(self.test_teacher)
        self.assert403('quests:ajax_approval_info', args=[self.submission.id])

    def test_ajax_approval_info__non_ajax_post_returns_403(self):
        """ This view is only accessible by an ajax POST request """
        self.client.force_login(self.test_teacher)
        response = self.client.post(
            reverse('quests:ajax_approval_info', args=[self.submission.id])
        )
        self.assertEqual(response.status_code, 403)

    def test_ajax_approval_info__ajax_get_returns_404(self):
        """ This view is only accessible by an ajax POST request """
        self.client.force_login(self.test_teacher)
        response = self.client.get(
            reverse('quests:ajax_approval_info', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_approval_info__returns_json(self):
        """A teacher's ajax POST returns a JsonResponse with the submission in context; missing id 404s."""
        self.client.force_login(self.test_teacher)
        response = self.client.post(
            reverse('quests:ajax_approval_info', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)

        self.assertEqual(type(response), JsonResponse)

        # includes the submission in context as s
        self.assertEqual(response.context['s'], self.submission)

        # the approval view is where a teacher reads the staff-only instructor notes
        self.assertIn(self.INSTRUCTOR_NOTES, response.json()['quest_info_html'])

        # Without a submission ID fails, 404:
        response = self.client.post(
            reverse('quests:ajax_approval_root'),  # what the heck is this used for?!
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_approval_info__student_is_denied_their_own_submission(self):
        """This is the teachers' approval view: a student can't read it even for their own work.

        The template it renders includes the quest's Instructor Notes, which are staff-only.
        """
        self.client.force_login(self.test_student)
        response = self.client.post(
            reverse('quests:ajax_approval_info', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, self.INSTRUCTOR_NOTES, status_code=403)

    def test_ajax_approval_info__student_is_denied_another_students_submission(self):
        """A student can't read another student's submission, which would leak their marking thread."""
        self.client.force_login(self.another_student)
        response = self.client.post(
            reverse('quests:ajax_approval_info', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, self.INSTRUCTOR_NOTES, status_code=403)

    def test_ajax_approval_info__anonymous_is_redirected_to_login(self):
        """An anonymous ajax POST is sent to the login page rather than served the submission."""
        url = reverse('quests:ajax_approval_info', args=[self.submission.id])
        response = self.client.post(url, content_type='application/json', HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertLoginRedirect(response, url)


class AjaxSubmissionInfoTest(ByteDeckTenantTestCase):
    """Tests for:
    def ajax_submission_info(request, submission_id=None)

    via

    url(r'^ajax_submission_info/(?P<submission_id>[0-9]+)/$', views.ajax_submission_info, name='ajax_info_in_progress'),
    url(r'^ajax_submission_info/(?P<submission_id>[0-9]+)/past/$', views.ajax_submission_info, name='ajax_info_past'),
    url(r'^ajax_submission_info/(?P<submission_id>[0-9]+)/completed/$', views.ajax_submission_info,
        name='ajax_info_completed'),
    url(r'^ajax_submission_info/$', views.ajax_submission_info, name='ajax_submission_root'),
    """

    @classmethod
    def setUpTestData(cls):
        """Create a student registered in the deck's semester, a quest, and one of the
        student's submissions shared across the tests."""
        cls.test_student = User.objects.create_user('test_student')
        # the registration is what makes the deck's semester theirs, so a submission stamped
        # with it reads as current work and one from another semester reads as past
        baker.make(
            'courses.CourseStudent', user=cls.test_student, course=baker.make('courses.Course'),
            semester=SiteConfig.get().active_semester,
        )
        cls.quest = baker.make(Quest)
        cls.submission = baker.make(QuestSubmission, user=cls.test_student)
        # cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)

    def setUp(self):
        """Set up a tenant-aware test client and log in the student."""
        self.client.force_login(self.test_student)

    def test_ajax_submission_info__get_returns_403(self):
        """ This view is only accessible by an ajax POST request """
        self.assert403('quests:ajax_info_in_progress', args=[self.submission.id])

    def test_ajax_submission_info__non_ajax_post_returns_403(self):
        """ This view is only accessible by an ajax POST request """
        response = self.client.post(
            reverse('quests:ajax_info_in_progress', args=[self.submission.id])
        )
        self.assertEqual(response.status_code, 403)

    def test_ajax_submission_info__ajax_get_returns_404(self):
        """An ajax GET (rather than POST) to this view returns 404."""
        response = self.client.get(
            reverse('quests:ajax_info_in_progress', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_submission_info__in_progress(self):
        """An in-progress submission returns JSON with completed and past both False; missing id 404s."""
        response = self.client.post(
            reverse('quests:ajax_info_in_progress', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)

        self.assertEqual(type(response), JsonResponse)

        # Check context variables
        self.assertEqual(response.context['s'], self.submission)
        self.assertFalse(response.context['completed'])
        self.assertFalse(response.context['past'])

        # Without a submission ID fails, 404:
        response = self.client.post(
            reverse('quests:ajax_submission_root'),  # what the heck is this used for?!
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 404)

    def test_ajax_submission_info__completed(self):
        """ url(r'^ajax_submission_info/(?P<submission_id>[0-9]+)/completed/$', views.ajax_submission_info,
        name='ajax_info_completed')
        """
        response = self.client.post(
            reverse('quests:ajax_info_completed', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )

        # Submission is NOT complete, so doesn't find it.
        # ? Is it a problem if it DOES find it?  If not, we don't need to test that possibility
        self.assertEqual(response.status_code, 404)

        # complete the submission
        self.submission.mark_completed()
        # Also needs to be current semester submission
        self.submission.semester = SiteConfig.get().active_semester
        self.submission.save()
        response = self.client.post(
            reverse('quests:ajax_info_completed', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)

        # Check context variables
        self.assertEqual(response.context['s'], self.submission)
        self.assertTrue(response.context['completed'])
        self.assertFalse(response.context['past'])

    def test_ajax_submission_info__past(self):
        """ Completed and in a past semester

        url(r'^ajax_submission_info/(?P<submission_id>[0-9]+)/past/$', views.ajax_submission_info, name='ajax_info_past')
        """
        self.submission.mark_completed()
        # a term the student has behind them, which is what "past" means: their current
        # semester comes from their registration, and this is not it
        self.submission.semester = baker.make(Semester, status=Semester.Status.ARCHIVED)
        self.submission.save()
        response = self.client.post(
            reverse('quests:ajax_info_past', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)

        # Check context variables
        self.assertEqual(response.context['s'], self.submission)
        self.assertFalse(response.context['completed'])
        self.assertTrue(response.context['past'])

    def test_ajax_submission_info__ta_sees_copy_quest_button(self):
        """A TA viewing a submission preview gets a 'copy quest' link so they can copy a started quest (#141)."""
        ta = User.objects.create_user('test_ta')
        ta.profile.is_TA = True
        ta.profile.save()
        self.client.force_login(ta)

        response = self.client.post(
            reverse('quests:ajax_info_in_progress', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)
        # The copy link targets the submission's underlying quest.
        self.assertContains(response, reverse('quests:quest_copy', args=[self.submission.quest.id]))

    def test_ajax_submission_info__non_ta_student_has_no_copy_button(self):
        """A regular (non-TA) student viewing a submission preview does not get the copy-quest link (#141)."""
        # setUp logs in the non-TA test_student
        response = self.client.post(
            reverse('quests:ajax_info_in_progress', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse('quests:quest_copy', args=[self.submission.quest.id]))

    def test_ajax_submission_info__student_cannot_fetch_another_students_submission(self):
        """A regular student requesting another student's in-progress submission gets a 404 (#2558).

        The in-progress preview is scoped to the requester unless they are staff or a TA, so a regular
        student cannot read another student's answers and comment thread by posting someone else's id.
        """
        # setUp logs in test_student (a regular, non-TA student); other_submission belongs to a different student
        other_student = User.objects.create_user('other_student')
        other_submission = baker.make(QuestSubmission, user=other_student)

        response = self.client.post(
            reverse('quests:ajax_info_in_progress', args=[other_submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 404)

    def test_ajax_submission_info__staff_can_fetch_another_students_submission(self):
        """Staff may still preview any student's in-progress submission (#2558)."""
        teacher = User.objects.create_user('test_teacher', is_staff=True)
        self.client.force_login(teacher)

        response = self.client.post(
            reverse('quests:ajax_info_in_progress', args=[self.submission.id]),
            content_type='application/json',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['s'], self.submission)


class AjaxFlagTest(ByteDeckTenantTestCase):
    """Tests for:
    def ajax_flag(request)

    via

    url(r'^ajax_flag/$', views.ajax_flag, name='ajax_flag'),
    """

    @classmethod
    def setUpTestData(cls):
        """Create a staff user and a submission to flag."""
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.submission = baker.make(QuestSubmission)

    def setUp(self):
        """Set up a tenant-aware test client and log in the staff user."""
        self.client.force_login(self.test_teacher)

    def test_ajax_flag__ajax_post_flags_submission(self):
        """An ajax POST records the requesting staff user as the submission's flagged_by and returns JSON."""
        self.assertIsNone(self.submission.flagged_by)
        response = self.client.post(
            reverse('quests:ajax_flag'),
            data={'submission_id': self.submission.id},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(type(response), JsonResponse)

        self.submission.refresh_from_db()
        self.assertEqual(self.submission.flagged_by, self.test_teacher)

    def test_ajax_flag__ajax_get_returns_404(self):
        """An ajax GET (rather than POST) to this view returns 404."""
        response = self.client.get(
            reverse('quests:ajax_flag'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 404)


class DetailViewTest(ByteDeckTenantTestCase):
    """ Tests for:

            def detail(request, quest_id):

            via

            url(r'^(?P<quest_id>[0-9]+)/$', views.detail, name='quest_detail'),
    """

    @classmethod
    def setUpTestData(cls):
        """Create a teacher, a student, and a quest shared across the tests."""
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.test_student = User.objects.create_user('test_student')

        cls.quest = baker.make(Quest, name="Test Quest")

    def setUp(self):
        """Set up a tenant-aware test client and log in the student."""
        self.client.force_login(self.test_student)

    def test_detail__quest_is_available(self):
        """When the quest is available, the detail view renders with available=True."""
        with patch('quest_manager.models.Quest.is_available', return_value=True):
            response = self.client.get(reverse('quests:quest_detail', args=[self.quest.id]))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['available'])

    def test_detail__preview_available_to_student_without_course(self):
        """A quest available outside a course is shown as available to a student with no current course."""
        self.client.force_login(self.test_student)

        quest_avail_outside_course = baker.make(Quest, available_outside_course=True)

        with patch('profile_manager.models.Profile.has_current_course', return_value=False):
            response = self.client.get(quest_avail_outside_course.get_absolute_url())

        self.assertTrue(response.context['available'])

    def test_detail__quest_is_editable(self):
        """When the quest is editable, the detail view renders with available=True."""
        with patch('quest_manager.models.Quest.is_editable', return_value=True):
            response = self.client.get(reverse('quests:quest_detail', args=[self.quest.id]))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['available'])

    def test_detail__not_available_nor_editable_shows_preview(self):
        """ Should only display a preview version of the quest
        """

        # Quest won't be editable by a student by default, so no need to patch that
        with patch('quest_manager.models.Quest.is_available', return_value=False):
            response = self.client.get(reverse('quests:quest_detail', args=[self.quest.id]))

        # they don't have a submission in progress, so display a restricted version
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['available'])

        self.assertContains(response, "Quest Preview")  # Should be something on the page indicating it's a preview
        self.assertNotContains(response, "Start Quest")  # Definitely no "Start Quest" button

    def test_detail__not_available_but_submission_exists_redirects(self):
        """ If they have a submission, it should redirect to that,
        otherwise only display a (preview) version of the quest
        """

        # create a submission for them.  Doesn't have to be current semester
        sub = baker.make(QuestSubmission, quest=self.quest, user=self.test_student)

        # Quest won't be editable by a student by default, so no need to patch that
        with patch('quest_manager.models.Quest.is_available', return_value=False):
            response = self.client.get(reverse('quests:quest_detail', args=[self.quest.id]))

        # Should redirect them to the submission's page
        self.assertRedirects(response, reverse('quests:submission', args=[sub.id]))

    def test_detail__export_button_follows_export_permission(self):
        """The detail page renders the Library export button for a user who may export,
        and not for one who may not.

        The button bar asks the `can_export_to_library` template tag itself (issue
        #2536), so this exercises the tag through a full page render.
        """
        # Make a staff user
        self.client.force_login(self.test_teacher)

        site_config = SiteConfig.get()
        site_config.allow_staff_export = True
        site_config.enable_shared_library = True
        site_config.full_clean()
        site_config.save()

        # Staff user in a normal tenant schema, with staff export allowed
        response = self.assert200('quests:quest_detail', args=[self.quest.id])
        self.assertContains(response, 'Export this quest to the Library')

        # A student may not export, so they get no export button
        self.client.force_login(self.test_student)
        response = self.assert200('quests:quest_detail', args=[self.quest.id])
        self.assertNotContains(response, 'Export this quest to the Library')

    def test_detail__staff_see_why_students_cannot_start_the_quest(self):
        """A teacher viewing a quest students can't start gets a banner at the top of the page
        listing each reason, so a missing quest isn't a mystery (#2966)."""
        self.client.force_login(self.test_teacher)
        campaign = baker.make(Category, title="Photography", published=False)
        quest = baker.make(Quest, name="Light and Shadow", published=False, campaign=campaign)

        response = self.client.get(quest.get_absolute_url())

        soup = BeautifulSoup(response.content, 'html.parser')
        banner = soup.select_one(f'#quest-unavailable-{quest.id}')
        self.assertIsNotNone(banner)
        self.assertIn("Students can't start this quest", banner.get_text())
        self.assertEqual(
            [li.get_text(strip=True) for li in banner.select('li')],
            ["It's a draft: Published isn't ticked on its form.", "Its campaign, Photography, isn't published."],
        )
        # It comes before the quest's own content.
        content = response.content.decode()
        self.assertLess(content.index(f'quest-unavailable-{quest.id}'), content.index(f'quest-info-{quest.id}'))

    def test_detail__no_banner_for_a_quest_students_can_start(self):
        """A quest open to students gets no banner, even for a teacher (#2966)."""
        self.client.force_login(self.test_teacher)
        response = self.client.get(self.quest.get_absolute_url())
        self.assertNotContains(response, f'quest-unavailable-{self.quest.id}')
        self.assertNotContains(response, "Students can't start this quest")

    def test_detail__students_get_no_banner(self):
        """The banner is for staff: a student opening a draft quest's page doesn't get it (#2966)."""
        quest = baker.make(Quest, published=False)
        response = self.client.get(quest.get_absolute_url())
        self.assertNotContains(response, f'quest-unavailable-{quest.id}')


class ApproveViewTest(ByteDeckTenantTestCase):
    """ Tests for:

            def approve(request, submission_id):

            via

            url(r'^submission/(?P<submission_id>[0-9]+)/approve/$', views.approve, name='approve'),
    """

    @classmethod
    def setUpTestData(cls):
        """Create a student, a teacher, a quest, and a submission shared across the tests."""
        cls.test_student = User.objects.create_user('test_student')
        cls.test_teacher = User.objects.create_user('test_teacher', is_staff=True)

        cls.quest = baker.make(Quest, name="Test Quest")
        cls.sub = baker.make(QuestSubmission, quest=cls.quest, user=cls.test_student)

    def setUp(self):
        """Set up a tenant-aware test client and log in the teacher."""
        self.client.force_login(self.test_teacher)

    def test_approve__get_returns_404(self):
        """ This view is only accessible via POST """
        self.assert404('quests:approve', args=[self.sub.id])

    def test_approve__approver_who_is_a_teacher_not_re_added_to_affected_users(self):
        """When the approving staff member is already one of the student's current_teachers,
        the approval notification's affected_users stays just the student rather than re-adding
        the teachers (the not-in-teachers_list branch of get_notification_kwargs is skipped)."""
        # current_teachers returns the approver, so the "extend affected_users" branch is skipped.
        with patch('profile_manager.models.Profile.current_teachers', return_value=[self.test_teacher]), \
                patch('quest_manager.views.notify.send') as mock_notify:
            response = self.client.post(
                reverse('quests:approve', args=[self.sub.id]),
                data={'comment_text': 'Nice work', 'approve_button': True},
            )
        self.assertEqual(response.status_code, 302)

        # Isolate the approval notification (a badge grant could fire its own notify.send).
        approval_calls = [c for c in mock_notify.call_args_list if c.kwargs.get('verb') == 'approved']
        self.assertEqual(len(approval_calls), 1)
        self.assertEqual(approval_calls[0].kwargs['affected_users'], [self.sub.user])

    def test_approve__invalid_form_renders_submission_page(self):
        """A non-ajax POST with an invalid awards value re-renders the submission page (form_invalid)."""
        # An 'awards' value routes to SubmissionFormStaff, and an id that is not a
        # manually-granted badge fails the ModelMultipleChoiceField validation.
        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'awards': [999999], 'approve_button': True},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'quest_manager/submission.html')
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.is_approved)  # the invalid submission did nothing

    def test_approve__invalid_form_keeps_the_past_work_panel(self):
        """The page re-rendered with the teacher's errors keeps the "Past Submissions and Replies"
        panel, which staff always see (#2970)."""
        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'awards': [999999], 'approve_button': True},
        )

        self.assertContains(response, 'Past Submissions and Replies')

    def test_approve__with_comment_quick_reply_form(self):
        """Approving via the quick reply form approves the submission, adds the comment, and notifies the student."""
        comment_text = "Lorum Ipsum"
        quick_reply_form_data = {
            'comment_text': comment_text,
            'approve_button': True
        }

        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data=quick_reply_form_data
        )
        self.assertRedirects(response, reverse('quests:approvals'))

        # This submission should now be approved
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_approved)

        # And the submission should have a comment
        from comments.models import Comment
        comments = Comment.objects.all_with_target_object(self.sub)
        self.assertEqual(comments.count(), 1)
        self.assertEqual(comments.first().text, f'<p>{comment_text}</p>')

        # And the student should have a notification
        # get_user_target is a weird method, should probably be refactored or better documented...
        notification_for_sub = Notification.objects.get_user_target(self.test_student, self.sub)
        self.assertTrue(notification_for_sub)  # not empty or blank or None...etc

        # And the approver should have gotten a django success message
        # Why doesn't this work?
        # https://stackoverflow.com/questions/2897609/how-can-i-unit-test-django-messages
        # messages = list(response.context['messages'])
        # self.assertEqual(len(messages), 1)
        # self.assertEqual(messages[0].tags, 'success')

    def _decision_notification(self, verb):
        """The student's notification of the teacher's decision, for the preview tests below.

        Args:
            verb (str): the decision, such as "approved" or "returned".

        Returns:
            Notification: the one the student got.
        """
        return Notification.objects.get(recipient=self.test_student, verb=verb)

    def test_approve__notification_previews_the_teachers_comment(self):
        """The student's notification of an approval previews the comment the teacher wrote, as a
        teacher's notification of a comment does, and links straight to it (#2848)."""
        self.client.post(reverse('quests:approve', args=[self.sub.id]), data={
            'comment_text': '<p>Great work on the <b>diagram</b>!</p>', 'approve_button': True,
        })

        comment = Comment.objects.all_with_target_object(self.sub).get()
        notification = self._decision_notification('approved')
        self.assertEqual(notification.action_object, comment)
        self.assertIn('with "Great work on the diagram!"', str(notification))
        self.assertIn('with "Great work on the diagram!"', notification.get_link())
        self.assertTrue(notification.get_url().endswith(f'{self.sub.get_absolute_url()}#comment-{comment.id}'))

    def test_return__notification_previews_the_teachers_comment(self):
        """Returning a submission with a comment previews the comment in the student's
        notification too (#2848)."""
        self.client.post(reverse('quests:approve', args=[self.sub.id]), data={
            'comment_text': '<p>Please add a screenshot of your code.</p>', 'return_button': True,
        })

        notification = self._decision_notification('returned')
        self.assertEqual(notification.action_object, Comment.objects.all_with_target_object(self.sub).get())
        self.assertIn('with "Please add a screenshot of your code."', str(notification))

    def test_approve__notification_previews_an_image_as_a_thumbnail(self):
        """An image in the teacher's comment shows in the preview as a thumbnail, at the height a
        teacher's notifications give one (#2848)."""
        self.client.post(reverse('quests:approve', args=[self.sub.id]), data={
            'comment_text': '<p>Like this: <img src="/media/example.png" style="width: 900px;"></p>',
            'approve_button': True,
        })

        image = BeautifulSoup(str(self._decision_notification('approved')), 'html.parser').find('img')
        self.assertEqual(image['src'], '/media/example.png')
        self.assertEqual(image['height'], '20px')

    def test_approve__blank_comment_leaves_the_notification_without_a_preview(self):
        """With nothing written, the comment holds the deck's approval text, which the
        notification leaves out since it only repeats the verb; the link goes to the submission."""
        self.client.post(reverse('quests:approve', args=[self.sub.id]), data={
            'comment_text': '<p><br></p>', 'approve_button': True,
        })

        notification = self._decision_notification('approved')
        self.assertIsNone(notification.action_object)
        self.assertNotIn(' with "', str(notification))
        self.assertTrue(notification.get_url().endswith(self.sub.get_absolute_url()))

    def test_approve__quick_reply_text_is_saved_in_a_paragraph(self):
        """A reply typed in the Approvals page's quick reply box arrives as bare text, and is saved
        in a paragraph like the editor's replies, keeping its line breaks (#2850)."""
        self.client.post(reverse('quests:approve', args=[self.sub.id]), data={
            'comment_text': 'Nice work.\nCheck your spelling next time.', 'approve_button': True,
        })

        comment = Comment.objects.all_with_target_object(self.sub).get()
        self.assertEqual(comment.text, '<p>Nice work.<br/>Check your spelling next time.</p>')

    def test_return__editor_reply_keeps_its_own_paragraphs(self):
        """A reply from the editor arrives in paragraphs already, and is saved as it came rather
        than inside another paragraph (#2850, #2713)."""
        self.client.post(reverse('quests:approve', args=[self.sub.id]), data={
            'comment_text': '<p>Nice work.</p><p>Check your spelling.</p>', 'return_button': True,
        })

        comment = Comment.objects.all_with_target_object(self.sub).get()
        self.assertEqual(comment.text, '<p>Nice work.</p><p>Check your spelling.</p>')

    def test_approve__with_badge_quick_reply_form(self):
        """ Test that the badge is granted """
        test_badge = baker.make('badges.Badge')
        comment_text = "Lorum Ipsum"
        quick_reply_form_data = {
            'comment_text': comment_text,
            'approve_button': True,
            'award': test_badge.id  # Note single award only for quick reply form
        }

        # Before, user has earned no badges
        badges_earned = self.test_student.badgeassertion_set.filter(badge=test_badge)
        self.assertEqual(badges_earned.count(), 0)

        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data=quick_reply_form_data
        )
        self.assertRedirects(response, reverse('quests:approvals'))

        # check that badge was awarded
        badges_earned = self.test_student.badgeassertion_set.filter(badge=test_badge)
        self.assertEqual(badges_earned.count(), 1)

    def test_approve__badge_message_links_the_badge_and_the_student(self):
        """A badge granted with an approval is named in a message linked to its page, with the
        student it went to linked to theirs, under the deck's own name for badges (#2808)."""
        test_badge = baker.make('badges.Badge')

        response = self.client.post(reverse('quests:approve', args=[self.sub.id]), data={
            'comment_text': "Lorum Ipsum", 'approve_button': True, 'award': test_badge.id,
        })

        messages = [message.message for message in get_messages(response.wsgi_request)]
        self.assertIn(
            f'{SiteConfig.get().custom_name_for_badge} <a href="{test_badge.get_absolute_url()}">{test_badge.name}</a> '
            f'granted to <a href="{self.test_student.profile.get_absolute_url()}">{self.test_student.username}</a>',
            messages,
        )

    def test_approve__other_teachers_student_notifies_current_teacher(self):
        """ When a teacher approves/rejects/comments on another teacher's student
        The student's actual teacher(s) should get notified

        self.test_teacher is logged in and approving submission in this test,
        so create another user as the current teacher
        """
        current_teacher = baker.make(User, is_staff=True)

        # ? Can't figure out how to mock this... so I guess need to actually setup the data structures
        # with patch('quest_manager.views.QuestSubmission.user.profile.get_current_teacher_list', return_value=[current_teacher]):
        # with patch('quest_manager.views.Profile.get_current_teacher_list', return_value=[current_teacher]):
        # with patch('profile_manager.models.Profile.get_current_teacher_list', return_value=[current_teacher]):
        # with patch('quest_manager.models.QuestSubmission.user.profile.get_current_teacher_list', return_value=[current_teacher]):
        # with patch('profile_manager.models.CourseStudent.objects.get_current_teacher_list', return_value=[current_teacher]):
        #     response = self.client.get(reverse('quests:quest_detail', args=[self.quest.id]))

        # # ! Gotta put student in a course with another teacher until I can figure out how to mock it.  failed attempts above.
        # test_block = baker.make('courses.Block', teacher=current_teacher)
        # baker.make('courses.StudentCourse', user=self.test_user, block=test_block)

        # response = self.client.get(reverse('quests:quest_detail', args=[self.quest.id]))

        comment_text = "Lorum Ipsum"
        quick_reply_form_data = {
            'comment_text': comment_text,
            'approve_button': True
        }

        # self.test_teacher is logged in in setUp()
        with patch('profile_manager.models.CourseStudent.objects.get_current_teacher_list', return_value=[current_teacher.id]):
            response = self.client.post(
                reverse('quests:approve', args=[self.sub.id]),
                data=quick_reply_form_data
            )
            self.assertRedirects(response, reverse('quests:approvals'))

        # The student AND current_teacher should have a notification
        # get_user_target is a weird method, should probably be refactored or better documented...
        notification_for_sub = Notification.objects.get_user_target(self.test_student, self.sub)
        self.assertTrue(notification_for_sub)  # not empty or blank or None...etc
        # The student's current teacher also gets a notification
        notification_for_sub = Notification.objects.get_user_target(current_teacher, self.sub)
        self.assertTrue(notification_for_sub)

    def test_approve__without_comment_uses_default_text(self):
        """ If no comment is provided when approving a quest, then the default approval comment from SiteConfig should be used"""
        quick_reply_form_data = {'comment_text': "", 'approve_button': True}
        self.client.post(reverse('quests:approve', args=[self.sub.id]), data=quick_reply_form_data)

        # Submission should now have a comment with the default approved comment text
        from comments.models import Comment
        comments = Comment.objects.all_with_target_object(self.sub)
        self.assertEqual(comments.count(), 1)
        self.assertEqual(comments.first().text, f"<p>{SiteConfig.get().blank_approval_text}</p>")

    def test_approve__empty_looking_comment_uses_default_text(self):
        """An editor the teacher typed nothing into gets the default text too (#2609).

        The editor posts markup rather than an empty string, so without asking what that
        markup renders as, a teacher who clicked into the box and pressed space or enter
        stores that markup as their approval comment. The student then sees an approval
        whose comment is blank space instead of the deck's configured wording.
        """
        from comments.models import Comment

        for empty in ("<p><br></p>", "<p></p>", "<p> </p>", "<p>&nbsp;</p>", "<p><br></p><p><br></p>"):
            with self.subTest(comment=empty):
                # a fresh quest each time: only one in-progress submission per quest per
                # student is allowed, so reusing one would trip that unique constraint
                sub = baker.make(QuestSubmission, quest=baker.make(Quest), user=self.test_student)
                self.client.post(
                    reverse('quests:approve', args=[sub.id]),
                    data={'comment_text': empty, 'approve_button': True},
                )

                comments = Comment.objects.all_with_target_object(sub)
                self.assertEqual(comments.count(), 1)
                self.assertEqual(comments.first().text, f"<p>{SiteConfig.get().blank_approval_text}</p>")

    def test_approve__comment_that_is_only_an_image_is_kept(self):
        """An approval comment made entirely of a pasted image is kept, not replaced.

        Stripping its tags leaves nothing, so an emptiness test judging on text alone would
        throw away a teacher's screenshot and substitute the default wording.
        """
        from comments.models import Comment

        image_comment = '<p><img src="/media/marked-up-work.png"></p>'
        self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'comment_text': image_comment, 'approve_button': True},
        )

        comments = Comment.objects.all_with_target_object(self.sub)
        self.assertEqual(comments.count(), 1)
        self.assertIn("marked-up-work.png", comments.first().text)

    def test_approve__with_multiple_badges_staff_form(self):
        """ Test that multiple badges can be granted from the SubmissionFormStaff form"""
        test_badge1 = baker.make('badges.Badge')
        test_badge2 = baker.make('badges.Badge')
        comment_text = "Lorum Ipsum"
        staff_form_data = {
            'approve_button': True,
            'comment_text': comment_text,
            'awards': [test_badge1.pk, test_badge2.pk]  # This is what triggers the logic to look for the other form.... bad!?
        }

        # no badges yet
        badges_earned = self.test_student.badgeassertion_set.all()
        self.assertEqual(badges_earned.count(), 0)

        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data=staff_form_data
        )
        self.assertRedirects(response, reverse('quests:approvals'))

        # check that two badges were awarded
        badges_earned = self.test_student.badgeassertion_set.all()
        self.assertEqual(badges_earned.count(), 2)

        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_approved)

        # And the submission should have a comment
        from comments.models import Comment
        comments = Comment.objects.all_with_target_object(self.sub)
        self.assertEqual(comments.count(), 1)
        self.assertIn(comment_text, comments.first().text)
        # Also there should be a note in the comment about each badge awarded:
        self.assertIn(test_badge1.name, comments.first().text)
        self.assertIn(test_badge2.name, comments.first().text)

        # And the student should have a notification
        # get_user_target is a weird method, should probably be refactored or better documented...
        notification_for_sub = Notification.objects.get_user_target(self.test_student, self.sub)
        self.assertTrue(notification_for_sub)  # not empty or blank or None...etc

    def test_approve__with_files_staff_form(self):
        """ Files can be uploaded and attached to comments when approving/commenting/rejecting quests
        and a link to the file is included in the comment.
        """
        # # create a file for testing
        # from django.core.files.uploadedfile import SimpleUploadedFile
        # # give it a unique name for easier testing, otherwise when re-testing,
        # # the name will be appended with stuff because the file already exists
        # import uuid
        # test_filename1 = str(uuid.uuid1().hex) + ".txt"
        # test_file1 = SimpleUploadedFile(test_filename1, b"file_content1", 'text/plain')
        # test_filename2 = str(uuid.uuid1().hex) + ".txt"
        # test_file2 = SimpleUploadedFile(test_filename2, b"file_content2", 'text/plain')
        test_files = create_two_test_files()
        staff_form_data = {
            'approve_button': True,
            'attachments': test_files
        }
        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            staff_form_data,
        )
        self.assertRedirects(response, reverse('quests:approvals'))

        # make sure the files exist
        from comments.models import Comment
        comment = Comment.objects.all_with_target_object(self.sub).first()
        self.assertTrue(comment)  # not empty or None etc
        comment_files_qs = comment.document_set.all()
        self.assertEqual(comment_files_qs.count(), 2)

        # make sure they are the correct
        comment_files = list(comment_files_qs)  # evalute qs so we can slice without weirdness
        import os
        self.assertEqual(os.path.basename(comment_files[0].docfile.name), test_files[0].name)
        self.assertEqual(os.path.basename(comment_files[1].docfile.name), test_files[1].name)

    def test_approve__comment_button_only_comments(self):
        """ The comment button should only leave a comment and not change the status of the submission """
        comment_text = "Lorum Ipsum"
        quick_reply_form_data = {
            'comment_text': comment_text,
            'comment_button': True
        }

        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data=quick_reply_form_data
        )
        self.assertRedirects(response, reverse('quests:approvals'))

        # This submission should NOT be approved because it was only commented on, not approved
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.is_approved)

        # And the submission should have a comment
        from comments.models import Comment
        comments = Comment.objects.all_with_target_object(self.sub)
        self.assertEqual(comments.count(), 1)
        self.assertEqual(comments.first().text, f'<p>{comment_text}</p>')

        # And the student should have a notification
        # get_user_target is a weird method, should probably be refactored or better documented...
        notification_for_sub = Notification.objects.get_user_target(self.test_student, self.sub)
        self.assertTrue(notification_for_sub)  # not empty or blank or None...etc

    def test_approve__comment_button_with_nothing_to_send_does_not_validate(self):
        """Comment pressed with nothing in the reply, no file and no badge leaves no comment and
        no notification (#2882), where it used to tell the student their teacher had commented and
        show them "(no comment added)". The form doesn't validate: the submission's page comes
        back with the staff form, and the reason on its comment box."""
        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'comment_button': True, 'comment_text': '<p><br></p>'},  # an untouched editor
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'quest_manager/submission.html')
        form = response.context['submission_form']
        self.assertIsInstance(form, SubmissionFormStaff)
        self.assertEqual(form.errors['comment_text'], ['Write a comment or attach a file, then press Comment.'])
        self.assertContains(response, 'Write a comment or attach a file, then press Comment.')
        self.assertFalse(Comment.objects.all_with_target_object(self.sub).exists())
        self.assertFalse(Notification.objects.filter(recipient=self.test_student).exists())

    def test_approve__comment_button_with_a_file_outside_the_attachments_field_does_not_validate(self):
        """Only the attachments field's files are saved with a comment, so a file posted under any
        other name doesn't count as something to send: the comment is still refused, rather than
        going out empty with nothing attached."""
        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'comment_button': True, 'comment_text': '', 'not_attachments': create_two_test_files()[:1]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['submission_form'].errors['comment_text'],
            ['Write a comment or attach a file, then press Comment.'],
        )
        self.assertFalse(Comment.objects.all_with_target_object(self.sub).exists())

    def test_approve__comment_button_with_nothing_to_send_keeps_the_tab_to_return_to(self):
        """Pressed in a quick reply on Quest Approvals, the refused comment still carries the tab
        it came from, so the comment written next returns there."""
        approvals_tab = reverse('quests:submitted_all')

        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'comment_button': True, 'comment_text': '', 'next': approvals_tab},
        )

        self.assertEqual(response.context['next'], approvals_tab)

    def test_approve__comment_button_with_only_a_file_sends_the_file(self):
        """A file on its own is something to send: the comment carries it, with no stand-in text
        beside it."""
        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'comment_button': True, 'comment_text': '', 'attachments': create_two_test_files()[:1]},
        )

        self.assertRedirects(response, reverse('quests:approvals'))
        comment = Comment.objects.all_with_target_object(self.sub).get()
        self.assertEqual(comment.document_set.count(), 1)
        self.assertEqual(comment.text, '')
        self.assertTrue(Notification.objects.filter(recipient=self.test_student).exists())

    def test_approve__comment_button_with_only_a_badge_says_the_badge_was_granted(self):
        """A badge on its own is something to send too: the comment says it was granted, with no
        stand-in text before it."""
        badge = baker.make(Badge, name="Bonus Badge")

        self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'comment_button': True, 'comment_text': '', 'award': badge.id},
        )

        comment = Comment.objects.all_with_target_object(self.sub).get()
        self.assertIn('Bonus Badge', comment.text)
        self.assertNotIn('no comment added', comment.text)
        self.assertNotIn('<p></p>', comment.text)

    def test_approve__return_button_marks_returned(self):
        """ The return button should mark the submission as returned """
        comment_text = "Lorum Ipsum"
        form_data = {'comment_text': comment_text, 'return_button': True}

        response = self.client.post(reverse('quests:approve', args=[self.sub.id]), data=form_data)
        self.assertRedirects(response, reverse('quests:approvals'))

        # This submission should be marked as returned
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_returned)

    def test_approve__return_button_without_comment_uses_default(self):
        """ When a submission is returned without comment, the SiteConfig's blank_return_text should be inserted """

        form_data = {'comment_text': "", 'return_button': True}

        response = self.client.post(reverse('quests:approve', args=[self.sub.id]), data=form_data)
        self.assertRedirects(response, reverse('quests:approvals'))

        from comments.models import Comment
        comments = Comment.objects.all_with_target_object(self.sub)
        self.assertEqual(comments.count(), 1)
        self.assertEqual(comments.first().text, f"<p>{SiteConfig.get().blank_return_text}</p>")

    def test_approve__nonexistent_submit_button_404(self):
        """Can this even happen?  Somehow the form was submitted with a button that doesn't exist"""
        form_data = {'non_existant_submit_button': True}
        response = self.client.post(reverse('quests:approve', args=[self.sub.id]), data=form_data)
        self.assertEqual(response.status_code, 404)

    def test_approve__skip_button_marks_no_xp(self):
        """ The skip button should mark the submission as approved and leave a comment,
            but not grant XP to the user
        """
        comment_text = "Lorum Ipsum"
        form_data = {'comment_text': comment_text, 'skip_button': True}

        response = self.client.post(reverse('quests:approve', args=[self.sub.id]), data=form_data)
        self.assertRedirects(response, reverse('quests:approvals'))

        # This submission should be marked as skipped (do_not_grant_xp)
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.do_not_grant_xp)

    def test_skip_button__no_comment(self):
        """ The skip button should leave a default comment if none if provided.
        """
        form_data = {'comment_text': "", 'skip_button': True}

        response = self.client.post(reverse('quests:approve', args=[self.sub.id]), data=form_data)
        self.assertRedirects(response, reverse('quests:approvals'))

        # And the submission should have a comment
        from comments.models import Comment
        comments = Comment.objects.all_with_target_object(self.sub)
        self.assertEqual(comments.count(), 1)
        self.assertEqual(comments.first().text, "<p>(Skipped - You were not granted XP for this quest)</p>")

    def test_approve__every_button_type_acts_and_returns_to_the_approvals_page(self):
        """Each of the four buttons does its job and sends the teacher back to the queue (#2689).

        The approvals page is where all four are pressed from, so each one ends in a redirect
        back to it, and the page it lands on is rebuilt from the database.
        """
        path = reverse('quests:approve', args=[self.sub.pk])
        approvals = reverse('quests:approvals')

        response = self.client.post(path, data={'approve_button': ''})
        self.assertRedirects(response, approvals)
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_approved)

        response = self.client.post(path, data={'return_button': ''})
        self.assertRedirects(response, approvals)
        self.sub.refresh_from_db()
        self.assertFalse(self.sub.is_approved)

        response = self.client.post(path, data={'skip_button': ''})
        self.assertRedirects(response, approvals)
        self.sub.refresh_from_db()
        self.assertTrue(self.sub.is_approved)

        response = self.client.post(path, data={'comment_button': '', 'comment_text': 'COMMENT TEXT'})
        self.assertRedirects(response, approvals)
        self.assertEqual(Comment.objects.filter(text='<p>COMMENT TEXT</p>').count(), 1)

        # no button returns 404
        self.assertEqual(self.client.post(path).status_code, 404)

    def test_approve__returns_to_the_tab_the_decision_was_made_from(self):
        """A teacher working through one tab is put back on it, not on the default one (#2689).

        The approvals page has four tabs and a my-groups/all toggle, so the page a decision was
        made from is rarely the one `quests:approvals` resolves to.
        """
        tab = reverse('quests:submitted_all')
        response = self.client.post(
            reverse('quests:approve', args=[self.sub.pk]),
            data={'approve_button': '', 'next': tab},
        )
        self.assertRedirects(response, tab)

    def test_approve__a_corrected_resubmission_still_returns_to_that_tab(self):
        """Where to go back to survives a form that does not validate (#2689).

        A form that fails validation sends the teacher to the submission page to fix it, and
        the corrected post is a fresh one: it carries only what that page puts in it.
        """
        tab = reverse('quests:submitted_all')

        # An 'awards' value routes to SubmissionFormStaff, and an id that is not a
        # manually-granted badge fails its validation.
        invalid = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'awards': [999999], 'approve_button': True, 'next': tab},
        )
        self.assertTemplateUsed(invalid, 'quest_manager/submission.html')
        self.assertContains(invalid, f'name="next" value="{tab}"')

        corrected = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'approve_button': '', 'next': tab},
        )
        self.assertRedirects(corrected, tab)

    def test_approve__an_off_host_next_is_not_carried_into_the_correction(self):
        """A `next` that is not followed is not written into the page either (#2689).

        The submission page renders it as a hidden field, so only a value that has already
        been checked belongs there.
        """
        response = self.client.post(
            reverse('quests:approve', args=[self.sub.id]),
            data={'awards': [999999], 'approve_button': True, 'next': 'https://evil.example.com/'},
        )
        self.assertTemplateUsed(response, 'quest_manager/submission.html')
        self.assertNotContains(response, 'evil.example.com')

    def test_approve__will_not_be_redirected_off_this_host(self):
        """A `next` pointing somewhere else is ignored rather than followed (#2689).

        The field is posted by the page, so a crafted one is the only way it carries an
        off-site url, and following it would make this view an open redirect.
        """
        response = self.client.post(
            reverse('quests:approve', args=[self.sub.pk]),
            data={'approve_button': '', 'next': 'https://evil.example.com/'},
        )
        self.assertRedirects(response, reverse('quests:approvals'))

    def test_approve__each_decision_shows_its_own_message_only(self):
        """The message about one approval is gone by the time the next one is made (#2687).

        Django clears a message once it has been displayed, and displaying it is something
        loading the page does. A decision that does not send the teacher back to a freshly
        loaded page therefore leaves its message in the session, to stack up at the top of the
        queue behind the next one.
        """
        # A second quest, since a student may only have one in-progress submission per quest.
        second = baker.make(QuestSubmission, quest=baker.make(Quest), user=self.test_student)

        self.client.post(reverse('quests:approve', args=[self.sub.pk]), data={'approve_button': ''})
        first_page = self.client.get(reverse('quests:approvals'))
        first_messages = [str(m) for m in first_page.context['messages']]
        self.assertEqual(len(first_messages), 1, first_messages)

        self.client.post(reverse('quests:approve', args=[second.pk]), data={'approve_button': ''})
        second_page = self.client.get(reverse('quests:approvals'))
        second_messages = [str(m) for m in second_page.context['messages']]
        self.assertEqual(len(second_messages), 1, second_messages)
        self.assertNotEqual(second_messages, first_messages)


class QuestTabListingTests(ByteDeckTenantTestCase):
    """The available, drafts and archived tabs are read a page at a time.

    Searching and ordering happen in the database, so each covers every quest in the tab
    rather than the page that was sent to the browser. A deck with a few hundred quests
    costs one page of rendering per request.
    """

    #: More quests than `paginate`'s default page, so the list spills onto a second page.
    QUEST_COUNT = 35

    @classmethod
    def setUpTestData(cls):
        """Publish a tab's worth of quests whose names and XP run opposite ways.

        Named so they sort into creation order and given XP that climbs with the name, so
        the highest-XP quests are exactly the ones the default order leaves on page two.
        """
        cls.teacher = User.objects.create_user('tab_listing_teacher', is_staff=True)
        cls.campaign = baker.make('quest_manager.Category', title='Aardvark Campaign')

        # Quest.name is unique, so these can't be made in one _quantity call
        for i in range(cls.QUEST_COUNT):
            baker.make(Quest, name=f'Zsort quest {i:02d}', xp=i, campaign=cls.campaign)

    def setUp(self):
        """Sign the teacher in: the available tab shows every published quest to staff."""
        super().setUp()
        self.client.force_login(self.teacher)

    def _names(self, url_name='quests:quests', **params):
        """The quest names on a tab's current page, in the order rendered.

        Args:
            url_name (str): the tab's url name.
            **params: query parameters for the request.

        Returns:
            list[str]: the quest names on that page, in order.
        """
        response = self.client.get(reverse(url_name), params)
        return [quest.name for quest in response.context['quests']]

    def test_quest_list__the_available_tab_sends_one_page_of_quests(self):
        """The tab carries a page rather than every quest the deck has published."""
        response = self.client.get(reverse('quests:quests'))

        page = response.context['quests']
        self.assertEqual(len(page), 30)
        self.assertGreater(page.paginator.count, 30)
        self.assertContains(response, 'page=2')

    def test_quest_list__searching_finds_a_quest_that_is_not_on_this_page(self):
        """The search covers the whole tab, so it reaches page two.

        A match on a later page is exactly what a search confined to the rendered rows
        cannot find, and the reader is told there is nothing rather than which page to try.
        """
        last = f'Zsort quest {self.QUEST_COUNT - 1:02d}'
        self.assertNotIn(last, self._names())

        self.assertEqual(self._names(q=last), [last])

    def test_quest_list__searching_matches_name_campaign_and_tag(self):
        """A quest matches on its own name, its campaign's title, or one of its tags."""
        tagged = baker.make(Quest, name='Recursion base cases', campaign=self.campaign)
        tagged.tags.add('python')

        self.assertIn('Recursion base cases', self._names(q='Recursion'))
        self.assertIn('Recursion base cases', self._names(q='python'))
        self.assertIn('Recursion base cases', self._names(q='Aardvark'))
        # Every word has to match something, though not all the same thing
        self.assertIn('Recursion base cases', self._names(q='recursion python'))
        self.assertNotIn('Recursion base cases', self._names(q='recursion ruby'))

    def test_quest_list__sorting_reaches_quests_that_are_not_on_the_current_page(self):
        """Ordering by XP brings the tab's highest-XP quests onto the first page."""
        default_first_page = self._names()
        highest_xp_first = self._names(sort='-xp')

        self.assertEqual(highest_xp_first[0], f'Zsort quest {self.QUEST_COUNT - 1:02d}')
        self.assertNotIn(highest_xp_first[0], default_first_page)

    def test_quest_list__a_search_and_a_sort_apply_together(self):
        """Ordering a search reorders its results rather than dropping the search."""
        names = self._names(q='Zsort', sort='-xp')

        self.assertEqual(names[0], f'Zsort quest {self.QUEST_COUNT - 1:02d}')
        for name in names:
            self.assertTrue(name.startswith('Zsort quest'), f'{name} is not one of the searched-for quests')

    def test_quest_list__a_column_this_tab_does_not_offer_is_ignored(self):
        """A stale or hand-made `?sort=` falls back to the tab's own order, not an error."""
        default_order = self._names()

        for unknown in ('tags', 'nonsense', 'name; drop table', '-'):
            with self.subTest(sort=unknown):
                response = self.client.get(reverse('quests:quests'), {'sort': unknown})

                self.assertEqual(response.status_code, 200)
                self.assertEqual([q.name for q in response.context['quests']], default_order)
                self.assertEqual(response.context['quest_sort_column'], '')

    def test_quest_list__the_table_carries_no_client_side_search_or_sort(self):
        """The tab's searching and ordering are the server's, so the table asks for neither.

        bootstrap-table would filter and reorder the rows it holds, which is one page, and
        answer a narrower question than the control appears to ask.
        """
        response = self.client.get(reverse('quests:quests'))

        self.assertNotContains(response, 'data-sortable="true"')
        self.assertNotContains(response, 'data-custom-search="multiKeywordSearch"')
        self.assertContains(response, 'name="q"')

    def test_quest_list__the_drafts_and_archived_tabs_are_paginated_and_searchable(self):
        """The other two quest tabs get the same treatment, since they share the template."""
        # Quest.name is unique, so these can't be made in one _quantity call
        for i in range(self.QUEST_COUNT):
            baker.make(Quest, name=f'Zdraft quest {i:02d}', published=False)

        for url_name in ('quests:drafts', 'quests:archived'):
            with self.subTest(tab=url_name):
                response = self.client.get(reverse(url_name))

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'name="q"')

        drafts = self._names('quests:drafts')
        self.assertEqual(len(drafts), 30)
        self.assertEqual(self._names('quests:drafts', q='Zdraft quest 34'), ['Zdraft quest 34'])

    def test_quest_list__the_badge_count_reports_the_tab_not_the_search(self):
        """The tab's badge keeps counting what the tab holds while a search narrows it.

        A count that moved with the search would leave the reader unable to tell how much
        the tab has without clearing what they typed.
        """
        # The deck is seeded with quests of its own, so the badge is measured rather than
        # assumed: what matters is that searching does not move it
        unsearched = self.client.get(reverse('quests:quests'))
        searched = self.client.get(reverse('quests:quests'), {'q': 'Zsort quest 00'})

        self.assertEqual(searched.context['num_available'], unsearched.context['num_available'])
        self.assertEqual(searched.context['num_matching_quests'], 1)
        self.assertGreater(searched.context['num_available'], 1)

    def test_quest_list__the_archived_tab_marks_a_quest_expired_only_by_its_dates(self):
        """The Archived tab colours a row as expired only when the quest's own dates have passed.

        Archiving says nothing about a quest's dates, so an archived quest with no expiry reads
        as current, and one whose expiry date has passed reads as expired (#2973).
        """
        no_expiry = baker.make(Quest, name='Archived, no expiry', archived=True, date_expired=None, time_expired=None)
        past_expiry = baker.make(Quest, name='Archived, past expiry', archived=True, date_expired=date(2000, 1, 1))

        response = self.client.get(reverse('quests:archived'))
        soup = BeautifulSoup(response.content, 'html.parser')

        self.assertNotIn('warning', soup.find(id=f'heading-quest-{no_expiry.id}')['class'])
        self.assertIn('warning', soup.find(id=f'heading-quest-{past_expiry.id}')['class'])


class SubmissionTabSortTests(ByteDeckTenantTestCase):
    """The approvals and submissions tabs order the whole tab, not one page of it.

    Both are paginated, so the browser holds a page rather than the list. A sort applied
    there answers a question about that page: which of these thirty was handed in first,
    rather than which submission in the queue was (#2582).
    """

    #: More submissions than `paginate`'s default page, so the list spills onto a second page.
    SUBMISSION_COUNT = 35

    @classmethod
    def setUpTestData(cls):
        """Hand in one submission per quest, each a minute earlier than the last.

        The queue's own order is newest first, so the oldest submissions are the ones left
        on page two. XP climbs with age, which puts the highest-XP submissions there too:
        a sort that only reached the current page could not bring them forward.
        """
        cls.teacher = User.objects.create_user('sort_tab_teacher', is_staff=True)
        cls.student = User.objects.create_user('sort_tab_student')
        semester = SiteConfig.get().active_semester

        cls.campaign_a = baker.make('quest_manager.Category', title='Aardvark Campaign')
        cls.campaign_z = baker.make('quest_manager.Category', title='Zebra Campaign')
        # all_completed() reads the student's own registration, so their completed tab is
        # empty without one however many submissions they have
        baker.make('courses.CourseStudent', user=cls.student, semester=semester)

        cls.submissions = []
        for i in range(cls.SUBMISSION_COUNT):
            quest = baker.make(
                Quest,
                name=f'Zsort quest {i:02d}',
                # From 5 up, so a skipped submission's 0 and a small requested amount
                # are both below every quest here rather than tying with one
                xp=i + 5,
                campaign=cls.campaign_a if i % 2 else cls.campaign_z,
            )
            cls.submissions.append(baker.make(
                QuestSubmission,
                quest=quest,
                user=cls.student,
                semester=semester,
                is_completed=True,
                is_approved=False,
                time_completed=timezone.now() - timedelta(minutes=i),
            ))

    def setUp(self):
        """Sign the teacher in, since the approvals tabs are staff only."""
        super().setUp()
        self.client.force_login(self.teacher)

    def _names(self, url_name, **params):
        """The quest names on a tab's current page, in the order rendered.

        Args:
            url_name (str): the tab's url name.
            **params: query parameters for the request.

        Returns:
            list[str]: the quest names on that page, in order.
        """
        response = self.client.get(reverse(url_name), params)
        tab = next(t for t in response.context['tab_list'] if t['active'])
        return [submission.quest.name for submission in tab['submissions']]

    def test_approvals__sorting_reaches_submissions_that_are_not_on_the_current_page(self):
        """Sorting by XP brings the queue's highest-XP submissions onto the first page.

        Those sit on page two in the default order, so a sort confined to the rows the
        browser holds could never surface them.
        """
        default_first_page = self._names('quests:submitted_all')
        highest_xp_first = self._names('quests:submitted_all', sort='-xp')

        self.assertEqual(highest_xp_first[0], f'Zsort quest {self.SUBMISSION_COUNT - 1:02d}')
        self.assertNotIn(highest_xp_first[0], default_first_page)

    def test_approvals__a_sort_applies_ascending_and_reverses_with_a_leading_minus(self):
        """`?sort=name` runs A to Z and `?sort=-name` runs the other way."""
        ascending = self._names('quests:submitted_all', sort='name')
        descending = self._names('quests:submitted_all', sort='-name')

        self.assertEqual(ascending[0], 'Zsort quest 00')
        self.assertEqual(descending[0], f'Zsort quest {self.SUBMISSION_COUNT - 1:02d}')

    def test_approvals__sorting_by_status_orders_by_the_time_the_column_shows(self):
        """The Status column shows when a submission was handed in, and sorts by that.

        The fixture hands each one in a minute earlier than the last, so ordering by status
        ascending puts the oldest first, which is the order a teacher works a queue in.
        """
        oldest_first = self._names('quests:submitted_all', sort='status')

        self.assertEqual(oldest_first[0], f'Zsort quest {self.SUBMISSION_COUNT - 1:02d}')

    def test_approvals__the_in_progress_tab_offers_no_sort_by_status(self):
        """In progress submissions show no time under Status, so it is not a sort link.

        Offering it would move nothing while still looking like a control that works.
        """
        response = self.client.get(reverse('quests:in_progress'))

        self.assertNotIn('status', response.context['sortable_columns'])
        self.assertNotContains(response, 'sort=status')

    def test_approvals__the_group_column_is_a_sort_link(self):
        """The {group} column sorts the whole tab from the server, like every other column (#2697)."""
        response = self.client.get(reverse('quests:submitted_all'))

        self.assertIn('group', response.context['sortable_columns'])
        self.assertContains(response, 'sort=group')
        # bootstrap-table's own sort would reorder the page underneath the links
        self.assertNotContains(response, 'data-sortable="true"')

    def test_approvals__a_column_this_tab_does_not_offer_is_ignored(self):
        """A stale or hand-made `?sort=` falls back to the tab's own order, not an error."""
        default_order = self._names('quests:submitted_all')

        for unknown in ('tags', 'nonsense', 'name; drop table', '-'):
            with self.subTest(sort=unknown):
                response = self.client.get(reverse('quests:submitted_all'), {'sort': unknown})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(self._names('quests:submitted_all', sort=unknown), default_order)
                self.assertEqual(response.context['sort_column'], '')
                self.assertFalse(response.context['sort_descending'])

    def test_approvals__a_skipped_submission_sorts_by_the_zero_it_shows(self):
        """A skipped submission grants no XP and shows 0, so it sorts as 0, not as its quest's XP.

        Its quest is worth more than any other here, so ordering by `quest__xp` would put
        it last ascending, while the reader is looking at a 0 in that cell.
        """
        rich_quest = baker.make(Quest, name='Zsort skipped quest', xp=999)
        baker.make(
            QuestSubmission, quest=rich_quest, user=self.student,
            semester=SiteConfig.get().active_semester,
            is_completed=True, is_approved=False, do_not_grant_xp=True,
            time_completed=timezone.now(),
        )

        lowest_xp_first = self._names('quests:submitted_all', sort='xp')

        self.assertEqual(lowest_xp_first[0], 'Zsort skipped quest')

    def test_approvals__a_student_entered_xp_submission_sorts_by_what_was_requested(self):
        """A quest whose XP the student enters sorts by the requested amount it shows.

        The quest is worth 999 but the student asked for 1, and 1 is what the cell shows.
        """
        student_priced = baker.make(
            Quest, name='Zsort requested quest', xp=999, xp_can_be_entered_by_students=True,
        )
        baker.make(
            QuestSubmission, quest=student_priced, user=self.student,
            semester=SiteConfig.get().active_semester,
            is_completed=True, is_approved=False, xp_requested=1,
            time_completed=timezone.now(),
        )

        lowest_xp_first = self._names('quests:submitted_all', sort='xp')
        highest_xp_first = self._names('quests:submitted_all', sort='-xp')

        self.assertEqual(lowest_xp_first[0], 'Zsort requested quest')
        self.assertNotEqual(highest_xp_first[0], 'Zsort requested quest')

    def test_approvals__the_headings_link_to_the_server_and_start_a_new_first_page(self):
        """A heading is a link carrying `sort=`, and drops the page it was clicked from.

        Page 2 of a queue by name holds different submissions than page 2 of it by XP.
        """
        response = self.client.get(reverse('quests:submitted_all'), {'page': 2})

        self.assertContains(response, 'sort=xp')
        self.assertNotContains(response, 'sort=xp&amp;page=2')

    def test_quest_list__the_completed_tab_sorts_by_campaign(self):
        """A student's own submissions tab sorts on the server too, campaign included."""
        self.client.force_login(self.student)
        for submission in self.submissions:
            QuestSubmission.objects.filter(pk=submission.pk).update(is_approved=True)

        response = self.client.get(reverse('quests:completed'), {'sort': 'campaign'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['sort_column'], 'campaign')
        campaigns = [s.quest.campaign.title for s in response.context['completed_submissions']]
        # Asserted non-empty: an ordering check passes vacuously on an empty tab
        self.assertGreater(len(campaigns), 1)
        self.assertEqual(campaigns, sorted(campaigns))

    def test_quest_list__a_tab_that_is_not_paginated_offers_no_sort(self):
        """The available tab's headings stay plain until that tab is paginated too.

        Its list is sent whole, so its client-side sort still reaches every row it holds.
        """
        self.client.force_login(self.student)

        response = self.client.get(reverse('quests:quests'))

        self.assertEqual(response.context['sortable_columns'], {})
        self.assertEqual(response.context['sort_column'], '')


class SubmissionTabSearchTests(ByteDeckTenantTestCase):
    """The approvals and submissions tabs search the whole tab, not the page on screen.

    Each searches what its own columns show: the approvals tabs name the student, and the
    submissions tabs name the campaign and tags. A match the reader cannot see in any
    column would look like the list ignoring what they typed (#2597).
    """

    #: More submissions than `paginate`'s default page, so a match can sit on page two.
    SUBMISSION_COUNT = 35

    @classmethod
    def setUpTestData(cls):
        """Fill a queue with submissions, and put one distinctive student at the end of it.

        The queue runs newest first, so the student handed in longest ago is on page two:
        a search confined to the rendered rows could not reach them.
        """
        cls.teacher = User.objects.create_user('search_tab_teacher', is_staff=True)
        cls.filler_student = User.objects.create_user('search_tab_filler')
        semester = SiteConfig.get().active_semester
        now = timezone.now()

        cls.campaign = baker.make('quest_manager.Category', title='Cartography Campaign')

        # Quest.name is unique, so these can't be made in one _quantity call
        for i in range(cls.SUBMISSION_COUNT):
            quest = baker.make(Quest, name=f'Zfiller quest {i:02d}', campaign=cls.campaign)
            baker.make(
                QuestSubmission, quest=quest, user=cls.filler_student, semester=semester,
                is_completed=True, is_approved=False, time_completed=now - timedelta(minutes=i),
            )

        # Last in, so oldest, so on the far side of the first page
        cls.needle_student = User.objects.create_user(
            'zzoldest', first_name='Ignatius', last_name='Featherstonehaugh',
        )
        cls.needle_student.profile.preferred_name = 'Iggy'
        cls.needle_student.profile.save()
        # all_completed() reads the student's own registration, so the completed tab is
        # empty without one however many submissions they have
        baker.make('courses.CourseStudent', user=cls.needle_student, semester=semester)
        cls.needle_quest = baker.make(Quest, name='Astrolabe Assembly', campaign=cls.campaign)
        cls.needle_quest.tags.add('navigation')
        cls.needle = baker.make(
            QuestSubmission, quest=cls.needle_quest, user=cls.needle_student, semester=semester,
            is_completed=True, is_approved=False, time_completed=now - timedelta(days=2),
        )
        # A second submission of theirs that matches none of the search terms, so the
        # student's own tab has something for the search to leave out
        cls.decoy_quest = baker.make(Quest, name='Sundial Basics', campaign=None)
        cls.decoy = baker.make(
            QuestSubmission, quest=cls.decoy_quest, user=cls.needle_student, semester=semester,
            is_completed=True, is_approved=False, time_completed=now - timedelta(days=3),
        )

    def setUp(self):
        """Sign the teacher in, since the approvals tabs are staff only."""
        super().setUp()
        self.client.force_login(self.teacher)

    def _names(self, url_name='quests:submitted_all', **params):
        """The quest names on a tab's current page, in the order rendered.

        Args:
            url_name (str): the tab's url name.
            **params: query parameters for the request.

        Returns:
            list[str]: the quest names on that page, in order.
        """
        response = self.client.get(reverse(url_name), params)
        tab = next(t for t in response.context['tab_list'] if t['active'])
        return [submission.quest.name for submission in tab['submissions']]

    def test_approvals__searching_finds_a_submission_that_is_not_on_this_page(self):
        """The search covers the queue, so it reaches a submission on a later page."""
        self.assertNotIn('Astrolabe Assembly', self._names())

        self.assertEqual(self._names(q='Astrolabe'), ['Astrolabe Assembly'])

    def test_approvals__searching_matches_every_name_the_user_column_shows(self):
        """The username and the preferred full name under it are all searchable.

        A teacher types whichever of them they know, so a surname has to find the student
        whether or not they set a preferred name.
        """
        # Searching a student turns up everything of theirs in the queue, not one row
        for term in ('zzoldest', 'Iggy', 'Featherstonehaugh'):
            with self.subTest(term=term):
                self.assertEqual(sorted(self._names(q=term)), ['Astrolabe Assembly', 'Sundial Basics'])

    def test_approvals__searching_matches_the_account_first_name_behind_a_preferred_one(self):
        """A student's account first name still matches when a preferred name is set.

        `Ignatius` is not on screen, `Iggy` is, but a teacher who only knows the roll can
        reasonably type either.
        """
        self.assertEqual(sorted(self._names(q='Ignatius')), ['Astrolabe Assembly', 'Sundial Basics'])

    def test_approvals__several_words_narrow_the_queue(self):
        """Every word has to match something, so adding a word cannot widen the results."""
        self.assertEqual(self._names(q='Astrolabe Iggy'), ['Astrolabe Assembly'])
        self.assertEqual(self._names(q='Astrolabe Nobody'), [])

    def test_approvals__a_column_this_tab_does_not_show_is_not_searched(self):
        """The approvals tabs have no campaign or tag column, so neither is searched.

        Matching on something the reader cannot see in any column reads as the list
        returning rows at random.
        """
        self.assertEqual(self._names(q='Cartography'), [])
        self.assertEqual(self._names(q='navigation'), [])

    def test_quest_list__the_submissions_tab_searches_its_campaign_and_tag_columns(self):
        """The student's own tabs show campaign and tags, so those are searchable there."""
        self.client.force_login(self.needle_student)
        QuestSubmission.objects.filter(pk__in=[self.needle.pk, self.decoy.pk]).update(is_approved=True)

        unsearched = self.client.get(reverse('quests:completed'))
        self.assertEqual(len(unsearched.context['completed_submissions']), 2)

        for term in ('Astrolabe', 'Cartography', 'navigation'):
            with self.subTest(term=term):
                response = self.client.get(reverse('quests:completed'), {'q': term})
                names = [s.quest.name for s in response.context['completed_submissions']]
                self.assertEqual(names, ['Astrolabe Assembly'])

    def test_approvals__a_search_that_matches_nothing_says_so_and_keeps_the_box(self):
        """An empty result explains itself, and the box keeps what was typed to clear it."""
        response = self.client.get(reverse('quests:submitted_all'), {'q': 'Nothingmatchesthis'})

        self.assertContains(response, 'No submissions in this tab match')
        self.assertContains(response, 'Nothingmatchesthis')
        self.assertEqual(response.context['num_matching_submissions'], 0)

    def test_approvals__the_match_count_agrees_with_its_number(self):
        """One result reads "1 submission matches", not "1 submission match"."""
        response = self.client.get(reverse('quests:submitted_all'), {'q': 'Astrolabe'})

        self.assertContains(response, '1 submission matches')

    def test_approvals__the_table_carries_no_client_side_search(self):
        """The tab's searching is the server's, so the table asks bootstrap-table for none.

        bootstrap-table would filter the rows it holds, which is one page, and report
        nothing found for a student sitting on the next one.
        """
        response = self.client.get(reverse('quests:submitted_all'))

        self.assertNotContains(response, 'data-custom-search="multiKeywordSearch"')
        self.assertNotContains(response, 'data-search="true"')
        self.assertContains(response, 'name="q"')

    def test_approvals__a_search_and_a_sort_apply_together(self):
        """Ordering a search reorders its results rather than dropping the search."""
        names = self._names(q='Zfiller', sort='name')

        self.assertEqual(names[0], 'Zfiller quest 00')
        for name in names:
            self.assertTrue(name.startswith('Zfiller quest'), f'{name} is not one of the searched-for quests')


class ApprovalsGroupColumnTest(ByteDeckTenantTestCase):
    """Sorting and filtering the approvals tabs by {group} (#2697).

    A student can be in several groups at once, so the column shows their names joined with
    commas. Both controls work from that: the sort orders by the whole joined string, and
    the filter keeps the submissions of anyone registered in the chosen group.
    """

    @classmethod
    def setUpTestData(cls):
        """Three students whose group cells differ, each with a submission awaiting approval.

        `zoe` is in no group at all, which is the empty cell the sort has to put somewhere,
        and `bo` is in two, which is the case a plain join would duplicate.
        """
        cls.teacher = User.objects.create_user('group_teacher', is_staff=True)
        semester = SiteConfig.get().active_semester

        cls.block_a = baker.make(Block, name='7A')
        cls.block_b = baker.make(Block, name='8B')

        cls.al = User.objects.create_user('al')          # cell reads "8B"
        cls.bo = User.objects.create_user('bo')          # cell reads "7A, 8B"
        cls.zoe = User.objects.create_user('zoe')        # cell is empty

        baker.make('courses.CourseStudent', user=cls.al, semester=semester, block=cls.block_b)
        baker.make('courses.CourseStudent', user=cls.bo, semester=semester, block=cls.block_a)
        baker.make('courses.CourseStudent', user=cls.bo, semester=semester, block=cls.block_b)

        cls.submissions = {}
        for student in (cls.al, cls.bo, cls.zoe):
            quest = baker.make(Quest, name=f'Quest for {student.username}')
            cls.submissions[student.username] = baker.make(
                QuestSubmission, quest=quest, user=student, semester=semester,
                is_completed=True, is_approved=False, time_completed=timezone.now(),
            )

    def setUp(self):
        """Sign the teacher in, since the approvals tabs are staff only."""
        super().setUp()
        self.client.force_login(self.teacher)

    def _usernames(self, **params):
        """The students on the submitted tab's current page, in the order rendered.

        Args:
            **params: query parameters for the request.

        Returns:
            list[str]: the usernames, in order.
        """
        response = self.client.get(reverse('quests:submitted_all'), params)
        tab = next(t for t in response.context['tab_list'] if t['active'])
        return [submission.user.username for submission in tab['submissions']]

    def test_approvals__sorting_by_group_orders_by_the_names_the_column_shows(self):
        """"7A, 8B" sorts between "7A" and "8B", because that is the string in the cell.

        Ordering by any one of a student's groups would put `bo` before or after `al` by a
        name the reader cannot tell was chosen; ordering by the joined string is the column
        read the way it is displayed.
        """
        self.assertEqual(self._usernames(sort='group'), ['bo', 'al', 'zoe'])

    def test_approvals__sorting_by_group_reverses_and_still_leaves_the_empty_cell_last(self):
        """Reversing flips the groups; a student in none has nothing to sort by either way."""
        self.assertEqual(self._usernames(sort='-group'), ['al', 'bo', 'zoe'])

    def test_approvals__sorting_by_group_lists_a_student_in_two_groups_once(self):
        """`bo` holds two registrations, and a join on them would put two rows on the page."""
        self.assertEqual(self._usernames(sort='group').count('bo'), 1)

    def test_approvals__the_sort_key_joins_the_names_with_the_separator_on_screen(self):
        """The joined sort key uses ", ", the separator the cell is rendered with.

        Group names chosen so the separator decides the answer: a student in "A" and "AB"
        shows "A, AB", which sorts before "AV". Joined with anything that sorts after "V",
        or with no separator at all, the two swap.
        """
        semester = SiteConfig.get().active_semester
        a, ab, av = (baker.make(Block, name=name) for name in ('A', 'AB', 'AV'))

        multi = User.objects.create_user('multi')          # cell reads "A, AB"
        single = User.objects.create_user('single')        # cell reads "AV"
        for student, blocks in ((multi, (a, ab)), (single, (av,))):
            for block in blocks:
                baker.make('courses.CourseStudent', user=student, semester=semester, block=block)
            baker.make(
                QuestSubmission, quest=baker.make(Quest), user=student, semester=semester,
                is_completed=True, is_approved=False, time_completed=timezone.now(),
            )

        ordered = self._usernames(sort='group')

        self.assertLess(ordered.index('multi'), ordered.index('single'))

    def test_approvals__filtering_by_group_keeps_only_that_groups_submissions(self):
        """Choosing a group narrows the tab to the students registered in it."""
        self.assertEqual(sorted(self._usernames(block=self.block_a.pk)), ['bo'])
        self.assertEqual(sorted(self._usernames(block=self.block_b.pk)), ['al', 'bo'])

    def test_approvals__the_group_filter_offers_the_groups_running_this_semester(self):
        """The dropdown is rendered with the groups a submission could actually be in."""
        response = self.client.get(reverse('quests:submitted_all'))

        self.assertEqual(
            sorted(block.name for block in response.context['group_filter_choices']),
            ['7A', '8B'],
        )
        self.assertContains(response, 'name="block"')

    def test_approvals__the_group_filter_applies_itself_when_it_is_chosen(self):
        """Choosing a group filters the tab there and then. The filter is a plain field in the
        tab's search form, so without the script that submits it on change it reads as inert:
        it only takes effect if the reader presses the search button afterwards (#2721)."""
        response = self.client.get(reverse('quests:submitted_all'))

        self.assertContains(response, 'js/list-filter-submit.js')

    def test_approvals__an_unknown_group_is_ignored_rather_than_refused(self):
        """A stale or hand-made `?block=` widens the tab back to everyone instead of erroring."""
        for unknown in ('999999', 'nonsense', '', '-1'):
            with self.subTest(block=unknown):
                response = self.client.get(reverse('quests:submitted_all'), {'block': unknown})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['current_group'], '')
                self.assertEqual(sorted(self._usernames(block=unknown)), ['al', 'bo', 'zoe'])

    def test_approvals__a_group_with_no_open_registration_is_not_offered(self):
        """A group nobody is in this semester would only ever return an empty page."""
        past_only = baker.make(Block, name='Last year')
        baker.make(
            'courses.CourseStudent', user=self.al, block=past_only,
            semester=baker.make(Semester, status=Semester.Status.ARCHIVED),
        )

        response = self.client.get(reverse('quests:submitted_all'))

        self.assertNotIn(past_only, list(response.context['group_filter_choices']))
        # and selecting it anyway leaves the tab alone rather than emptying it
        self.assertEqual(sorted(self._usernames(block=past_only.pk)), ['al', 'bo', 'zoe'])

    def test_approvals__the_group_filter_and_the_search_apply_together(self):
        """Searching within a group narrows that group, and the count reports what it found."""
        response = self.client.get(
            reverse('quests:submitted_all'), {'block': self.block_b.pk, 'q': 'al'})

        self.assertEqual(response.context['num_matching_submissions'], 1)
        self.assertContains(response, '1 submission matches "al" in this group.')
        self.assertEqual(self._usernames(block=self.block_b.pk, q='al'), ['al'])

    def test_approvals__the_group_filter_and_a_sort_apply_together(self):
        """Ordering a filtered tab reorders its results rather than dropping the filter."""
        self.assertEqual(self._usernames(block=self.block_b.pk, sort='group'), ['bo', 'al'])

    def test_approvals__the_page_and_sort_links_keep_the_chosen_group(self):
        """Every link on the page carries ?block=, so reordering does not widen the tab."""
        response = self.client.get(reverse('quests:submitted_all'), {'block': self.block_a.pk})

        self.assertContains(response, f'block={self.block_a.pk}')
        self.assertEqual(response.context['current_group'], self.block_a.pk)

    def test_quest_list__a_students_own_tabs_ignore_the_group_filter(self):
        """A student's tabs hold only their own submissions, so there is no group to pick between.

        The parameter is ignored rather than honoured, so a link copied from an approvals
        page cannot quietly empty a student's list of their own work. `al` is in 8B, so a
        filter on 7A would empty the tab if it were read here.
        """
        in_progress = baker.make(
            QuestSubmission, quest=baker.make(Quest, name='Still going'), user=self.al,
            semester=SiteConfig.get().active_semester, is_completed=False, is_approved=False,
        )
        self.client.force_login(self.al)
        mine = reverse('quests:inprogress')

        unfiltered = self.client.get(mine)
        filtered = self.client.get(mine, {'block': self.block_a.pk})

        # the tab really does hold their submission, so the comparison below is not empty
        self.assertEqual([s.pk for s in unfiltered.context['in_progress_submissions']], [in_progress.pk])
        self.assertEqual([s.pk for s in filtered.context['in_progress_submissions']], [in_progress.pk])
        self.assertNotContains(filtered, 'name="block"')

    def test_approvals__the_search_form_carries_the_sort_so_searching_keeps_it(self):
        """The filter and search are one GET form, which would otherwise drop an active sort."""
        response = self.client.get(reverse('quests:submitted_all'), {'sort': '-group'})

        self.assertContains(response, '<input type="hidden" name="sort" value="-group">')


class ApprovedTabGroupsTest(ByteDeckTenantTestCase):
    """The Approved tab lists a teacher's own groups, with "All" beside it for everyone's, the way
    the Submitted tab does (#2672)."""

    def setUp(self):
        """Two teachers with a group each, and a student in each group with a quest approved."""
        self.teacher, other_teacher = baker.make(User, is_staff=True, _quantity=2)
        semester = SiteConfig.get().active_semester
        self.quest = baker.make(Quest)
        self.approved = {}
        for whose, block_teacher in (('mine', self.teacher), ('theirs', other_teacher)):
            student = baker.make(User)
            baker.make('courses.CourseStudent', user=student, semester=semester,
                       block=baker.make('courses.Block', current_teacher=block_teacher))
            self.approved[whose] = baker.make(QuestSubmission, user=student, quest=self.quest, semester=semester,
                                              is_completed=True, is_approved=True)
        self.client.force_login(self.teacher)

    def approved_listed(self, url):
        """Load an approvals page and read which approved submissions its Approved tab lists.

        Args:
            url (str): the page to load.

        Returns:
            tuple: the response, and the set of the listed submissions' ids.
        """
        response = self.client.get(url)
        # Tabs: 0-In Progress, 1-Submitted, 2-Approved, 3-Flagged
        return response, {submission.id for submission in response.context['tab_list'][2]['submissions']}

    def groups_buttons(self, response):
        """The "My groups" / "All" pair in the page heading, as each link's url and style.

        Args:
            response (HttpResponse): the rendered approvals page.

        Returns:
            dict: each button's label mapped to (its url, its bootstrap button class).
        """
        # the pair as one unit, so the "All" of a quest's own semester choice is not mistaken for it
        found = re.search(
            r'href="([^"]+)"\s+class="btn (btn-\w+)">My groups</a>\s*<a href="([^"]+)"\s+class="btn (btn-\w+)">All</a>',
            response.content.decode(),
        )
        if found is None:
            return {}
        mine_url, mine_style, all_url, all_style = found.groups()
        return {'My groups': (mine_url, mine_style), 'All': (all_url, all_style)}

    def test_approvals__approved_tab_lists_the_teachers_own_groups(self):
        """By default the tab holds the approved work of the teacher's own students only."""
        response, listed = self.approved_listed(reverse('quests:approved'))

        self.assertEqual(listed, {self.approved['mine'].id})
        self.assertTrue(response.context['current_teacher_only'])

    def test_approvals__approved_all_tab_lists_every_teachers(self):
        """"All" holds every teacher's approved work."""
        response, listed = self.approved_listed(reverse('quests:approved_all'))

        self.assertEqual(listed, {submission.id for submission in self.approved.values()})
        self.assertFalse(response.context['current_teacher_only'])

    def test_approvals__approved_tab_offers_my_groups_and_all(self):
        """The heading offers both, with the one being shown picked out."""
        mine = self.groups_buttons(self.client.get(reverse('quests:approved')))
        everyone = self.groups_buttons(self.client.get(reverse('quests:approved_all')))

        self.assertEqual(mine, {
            'My groups': (reverse('quests:approved'), 'btn-primary'),
            'All': (reverse('quests:approved_all'), 'btn-default'),
        })
        self.assertEqual(everyone, {
            'My groups': (reverse('quests:approved'), 'btn-default'),
            'All': (reverse('quests:approved_all'), 'btn-primary'),
        })

    def test_approvals__submitted_tab_offers_its_own_pair(self):
        """The Submitted tab's pair still switches the Submitted tab."""
        buttons = self.groups_buttons(self.client.get(reverse('quests:submitted')))

        self.assertEqual(buttons, {
            'My groups': (reverse('quests:submitted'), 'btn-primary'),
            'All': (reverse('quests:submitted_all'), 'btn-default'),
        })

    def test_approvals__a_quests_past_approvals_are_every_teachers(self):
        """A quest's own list of past approvals is everyone's, as it was, and offers only its
        semester choice rather than the groups pair."""
        response, listed = self.approved_listed(reverse('quests:approved_for_quest', args=[self.quest.id]))

        self.assertEqual(listed, {submission.id for submission in self.approved.values()})
        self.assertEqual(self.groups_buttons(response), {})

    def test_approvals__the_decks_only_teacher_sees_every_approval(self):
        """On a deck where the signed-in teacher is the only one with groups, the heading offers no
        "My groups" / "All" pair, so the Approved tab lists everyone's.

        Narrowed to their own groups, it would leave out the approved work of a student in no
        group, with no "All" to reach it by.
        """
        Block.objects.update(current_teacher=self.teacher)
        in_no_group = baker.make(
            QuestSubmission, user=baker.make(User), quest=self.quest,
            semester=SiteConfig.get().active_semester, is_completed=True, is_approved=True,
        )

        response, listed = self.approved_listed(reverse('quests:approved'))

        self.assertEqual(listed, {submission.id for submission in self.approved.values()} | {in_no_group.id})
        self.assertEqual(self.groups_buttons(response), {})

    def test_approvals__with_several_teachers_a_student_in_no_group_is_under_all(self):
        """Where the pair is offered, a student in no group is not in the teacher's own groups,
        and "All" is where their approved work is found."""
        in_no_group = baker.make(
            QuestSubmission, user=baker.make(User), quest=self.quest,
            semester=SiteConfig.get().active_semester, is_completed=True, is_approved=True,
        )

        _, mine = self.approved_listed(reverse('quests:approved'))
        _, everyone = self.approved_listed(reverse('quests:approved_all'))

        self.assertNotIn(in_no_group.id, mine)
        self.assertIn(in_no_group.id, everyone)


class QuestSubmissionSummaryTest(ByteDeckTenantTestCase):
    """Tests for the staff QuestSubmissionSummary metrics view (quests:summary)."""

    @classmethod
    def setUpTestData(cls):
        """Create a staff teacher and a quest to summarize."""
        cls.teacher = User.objects.create_user('test_teacher', is_staff=True)
        cls.quest = baker.make(Quest, name="Summary Quest")

    def setUp(self):
        """Set up a tenant-aware test client and log in the teacher."""
        self.client.force_login(self.teacher)

    def test_summary__with_approved_submission_computes_stats(self):
        """With an approved submission, the summary reports the latest approval time and percent-returned.

        Exercises the 'has approved submissions' and 'count_total > 0' branches that an
        empty quest leaves uncovered.
        """
        baker.make(
            QuestSubmission, quest=self.quest, is_approved=True, is_completed=True,
            semester=SiteConfig.get().active_semester, time_approved=timezone.now(),
        )
        response = self.assert200('quests:summary', args=[self.quest.id])
        self.assertIsNotNone(response.context['latest_submission_time'])
        self.assertEqual(response.context['count_total'], 1)
        self.assertEqual(response.context['percent_returned'], 0)  # none returned -> 0%


class ApprovalsViewTest(ByteDeckTenantTestCase):
    """ Tests for:

            def approvals(request, quest_id=None):

            via

            url(r'^approvals/$', views.approvals, name='approvals'),
            url(r'^approvals/submitted/$', views.approvals, name='submitted'),
            url(r'^approvals/submitted/all/$', views.approvals, name='submitted_all'),
            url(r'^approvals/in-progress/$', views.approvals, name='in_progress'),
            url(r'^approvals/approved/$', views.approvals, name='approved'),
            url(r'^approvals/flagged/$', views.approvals, name='flagged'),
            url(r'^approvals/approved/(?P<quest_id>[0-9]+)/$', views.approvals, name='approved_for_quest'),
            url(r'^approvals/approved/(?P<quest_id>[0-9]+)/all/$', views.approvals, name='approved_for_quest_all'),
            # Unused:
            # url(r'^approvals/skipped/$', views.approvals, name='skipped'),
            # url(r'^approvals/submitted/(?P<quest_id>[0-9]+)/$', views.approvals, name='submitted_for_quest'),  # Not used
            # url(r'^approvals/returned/(?P<quest_id>[0-9]+)/$', views.approvals, name='returned_for_quest'), # Not used
            # url(r'^approvals/skipped/(?P<quest_id>[0-9]+)/$', views.approvals, name='skipped_for_quest'), # Not used
    """

    @classmethod
    def setUpTestData(cls):
        """Create a teacher, a student, a quest, and a submission shared across the tests."""
        # A teacher with a student (connected by the Block in the CourseStudent)
        cls.test_student = User.objects.create_user('test_student')
        cls.current_teacher = User.objects.create_user('test_current_teacher', is_staff=True)
        # current_teacher_block = baker.make('courses.Block', current_teacher=cls.current_teacher)
        # baker.make('courses.CourseStudent', block=current_teacher_block, user=cls.test_student, semester=SiteConfig.get().active_semester)

        # Don't need these, just patch where needed
        # A different student with a different teacher (in a different Block)
        # cls.test_student_of_other_teacher = User.objects.create_user('test_student_of_other_teacher')
        # cls.other_teacher = User.objects.create_user('test_other_teacher', is_staff=True)
        # other_teacher_block = baker.make('courses.Block', current_teacher=cls.other_teacher)
        # baker.make('courses.CourseStudent', block=other_teacher_block, user=cls.test_student, semester=SiteConfig.get().active_semester)

        cls.semester = SiteConfig.get().active_semester
        # the registration is what puts the student in this semester, so the submissions
        # stamped with it below count toward the XP the approvals here grant
        baker.make(
            'courses.CourseStudent', user=cls.test_student, course=baker.make('courses.Course'),
            semester=cls.semester,
        )
        cls.quest = baker.make(Quest, name="Test Quest")
        cls.sub = baker.make(QuestSubmission, quest=cls.quest)

    def setUp(self):
        """Set up a tenant-aware test client and log in the teacher."""
        self.client.force_login(self.current_teacher)

    def test_approvals__approve_buttons_post_their_form_normally(self):
        """Nothing on the approvals page intercepts the approve and return buttons (#2687, #2689).

        A script that posts them in the background and patches the page in place never reloads
        it, so Django never gets to display and clear its messages, and they pile up at the top
        of the queue, one per decision, for as long as the teacher stays on the page.
        """
        with patch(
            'quest_manager.views.QuestSubmission.objects.all_awaiting_approval',
            return_value=QuestSubmission.objects.filter(id=self.sub.id),
        ):
            response = self.client.get(reverse('quests:submitted'))

        self.assertContains(response, 'name=\'approve_button\'')
        # The two things only a background post needs: the url it posts to, and the key it
        # reads the rendered messages back out of.
        self.assertNotContains(response, 'ajax_submission_approve')
        self.assertNotContains(response, 'messages_html')
        # Reloading the page is what clears the messages, so the form says which page to
        # come back to (see test_approve__returns_to_the_tab_the_decision_was_made_from).
        self.assertContains(response, f'name="next" value="{reverse("quests:submitted")}"')

    def test_approvals__there_is_no_ajax_only_approve_route(self):
        """Approving goes through one url, the one the form's action names (#2689).

        A second route onto the same view is a url nothing on the site links to, which is a
        url nobody maintains and nobody notices going wrong.
        """
        with self.assertRaises(NoReverseMatch):
            reverse('quests:ajax_approve', args=[self.sub.id])

    def test_approvals__submitted_tab(self):
        """ Completed quests awaiting approval for current teacher (teachers are connected by Block)
        A student in a course (StudentCourse) in the teacher's block (Block) should have their submissions
        appear here
        """
        with patch('quest_manager.views.QuestSubmission.objects.all_awaiting_approval', return_value=QuestSubmission.objects.filter(id=self.sub.id)):
            response = self.client.get(reverse('quests:submitted'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(self.sub))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].SUBMITTED)
        # Tabs: 0-In Progress, 1-Submitted, 2-Approved, 3- Flagged
        self.assertTrue(response.context['tab_list'][1]['active'])
        self.assertTrue(response.context['current_teacher_only'])
        self.assertIsNone(response.context['quest'])
        self.assertURLEqual(response.context['tab_list'][1]['url'], reverse('quests:submitted'))

    def test_approvals__submitted_all_tab(self):
        """ All completed quests awaiting approvel, even for students with another teacher (teachers are connected by Block)
        """
        with patch('quest_manager.views.QuestSubmission.objects.all_awaiting_approval', return_value=QuestSubmission.objects.filter(id=self.sub.id)):
            response = self.client.get(reverse('quests:submitted_all'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(self.sub))
        # Tabs: 0-In Progress, 1-Submitted, 2-Approved, 3- Flagged
        self.assertTrue(response.context['tab_list'][1]['active'])
        self.assertFalse(response.context['current_teacher_only'])
        self.assertIsNone(response.context['quest'])
        self.assertURLEqual(response.context['tab_list'][1]['url'], reverse('quests:submitted'))

    def test_approvals__in_progress_tab(self):
        """ Completed quests for current teacher that have been returned to the student. """
        with patch('quest_manager.views.QuestSubmission.objects.all_not_completed', return_value=QuestSubmission.objects.filter(id=self.sub.id)):
            response = self.client.get(reverse('quests:in_progress'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(self.sub))
        # Tabs: 0-In Progress, 1-Submitted, 2-Approved, 3- Flagged
        self.assertTrue(response.context['tab_list'][0]['active'])
        self.assertTrue(response.context['current_teacher_only'])
        self.assertIsNone(response.context['quest'])
        self.assertURLEqual(response.context['tab_list'][0]['url'], reverse('quests:in_progress'))

    def test_approvals__approved_tab(self):
        """ Completed quests (submissions) that have been approved by a teacher """

        with patch('quest_manager.views.QuestSubmission.objects.all_approved', return_value=QuestSubmission.objects.filter(id=self.sub.id)):
            response = self.client.get(reverse('quests:approved'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(self.sub))
        # Tabs: 0-In Progress, 1-Submitted, 2-Approved, 3- Flagged
        self.assertTrue(response.context['tab_list'][2]['active'])
        self.assertTrue(response.context['current_teacher_only'])
        self.assertIsNone(response.context['quest'])
        self.assertURLEqual(response.context['tab_list'][2]['url'], reverse('quests:approved'))

    def test_approve__normal_quest(self):
        """ Checks if approving a quest submission that causes a user's XP to go over
        the threshold for 'Digital Novice' rank (60 XP) generates a notification
        """
        # digital novice is 60 xp
        # create quest that can hit that rank with 2 submissions
        self.assertTrue(Rank.objects.filter(name='Digital Novice').exists())
        quest = baker.make(Quest, xp=40, max_repeats=-1)

        # confirm theres no false positive with the notification
        # as 40 xp (submission) < 60 xp (rank)
        submission1 = baker.make(QuestSubmission, quest=quest, user=self.test_student, is_completed=True, semester=self.semester)
        response = self.client.post(reverse('quests:approve', args=[submission1.id]), data={'comment_text': "", 'approve_button': True})
        self.assertEqual(response.status_code, 302)

        # notifications: approved
        self.assertEqual(Notification.objects.all_for_user(self.test_student).count(), 1)

        # another approved submission should rank self.test_student up
        # as 80 xp (40 + 40 xp) > 60 xp (rank)
        submission2 = baker.make(QuestSubmission, quest=quest, user=self.test_student, is_completed=True, semester=self.semester)
        response = self.client.post(reverse('quests:approve', args=[submission2.id]), data={'comment_text': "", 'approve_button': True})
        self.assertEqual(response.status_code, 302)

        # notifications: 2 approved, 1 promoted
        self.assertEqual(Notification.objects.all_for_user(self.test_student).count(), 3)

        # assert that xp matches rank
        self.test_student.refresh_from_db()
        self.assertEqual(self.test_student.profile.xp_cached, 80)

    def test_approve__custom_xp(self):
        """ Checks if approving a quest submission with custom xp that causes user's XP to go over
        the threshold for 'Digital Novice' rank (60 XP) generates a notification
        """
        self.assertTrue(Rank.objects.filter(name='Digital Novice').exists())

        # Ensure rank popup will only show if xp_requested is taken into account.
        # if not it wont since standard xp is 40 (40 xp < 60 xp (rank))
        # request xp is 80 (80 xp > 60 xp (rank))
        quest = baker.make(Quest, xp=40, xp_can_be_entered_by_students=True)
        submission_custom_xp = baker.make(
            QuestSubmission, quest=quest, user=self.test_student, is_completed=True, semester=self.semester, xp_requested=80
        )

        #
        response = self.client.post(reverse('quests:approve', args=[submission_custom_xp.id]), data={'comment_text': "", 'approve_button': True})
        self.assertEqual(response.status_code, 302)

        # notifications: 1 approved, 1 promoted
        self.assertEqual(Notification.objects.all_for_user(self.test_student).count(), 2)

        # assert that xp matches rank
        self.test_student.refresh_from_db()
        self.assertEqual(self.test_student.profile.xp_cached, 80)

    def test_approvals__flagged_tab(self):
        """The flagged tab lists flagged submissions and activates the Flagged tab."""
        with patch('quest_manager.views.QuestSubmission.objects.flagged', return_value=QuestSubmission.objects.filter(id=self.sub.id)):
            response = self.client.get(reverse('quests:flagged'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(self.sub))
        # Tabs: 0-In Progress, 1-Submitted, 2-Approved, 3- Flagged
        self.assertTrue(response.context['tab_list'][3]['active'])
        self.assertTrue(response.context['current_teacher_only'])
        self.assertIsNone(response.context['quest'])
        self.assertURLEqual(response.context['tab_list'][3]['url'], reverse('quests:flagged'))

    def test_approvals__approved_for_quest(self):
        """ Approved submissions of only this specific quest, regardless of teacher """

        with patch('quest_manager.views.QuestSubmission.objects.all_approved', return_value=QuestSubmission.objects.filter(id=self.sub.id)):
            response = self.client.get(reverse('quests:approved_for_quest', args=[self.quest.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(self.sub))
        # Tabs: 0-In Progress, 1-Submitted, 2-Approved, 3- Flagged
        self.assertTrue(response.context['tab_list'][2]['active'])
        self.assertTrue(response.context['current_teacher_only'])
        self.assertEqual(response.context['quest'], self.quest)
        self.assertURLEqual(response.context['tab_list'][2]['url'], reverse('quests:approved'))

    def test_approvals__approved_for_quest_all(self):
        """The 'all' variant shows approvals of this quest across all semesters (past_approvals_all=True)."""
        with patch('quest_manager.views.QuestSubmission.objects.all_approved', return_value=QuestSubmission.objects.filter(id=self.sub.id)):
            response = self.client.get(reverse('quests:approved_for_quest_all', args=[self.quest.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['quest'], self.quest)
        self.assertTrue(response.context['past_approvals_all'])

    def test_approvals__my_groups_all_button_rendered(self):
        """My groups/all button SHOULD NOT be rendered when there is only one user with assigned blocks AND that user is the current user"""

        # Only one user with assigned blocks but that user is not the current user (button should be rendered)

        # Currently the only user with assigned blocks is "owner", who is assigned block "Default", The user for this test is "current_teacher"
        response = self.client.get(reverse('quests:approvals'))
        self.assertContains(response, 'My groups')

        # Multiple users with assigned blocks (button should be rendered)

        # Make new block that's assigned to the current user
        baker.make(Block, name='New Test Block', current_teacher=self.current_teacher)
        # Users with assigned blocks are now "owner" and "current_teacher"
        response = self.client.get(reverse('quests:approvals'))
        self.assertContains(response, 'My groups')

        # Only one user with assigned blocks and that user is the current user (button should NOT be rendered)

        # Get default block and re-assign to current user
        default_block = Block.objects.get(name='Default')
        default_block.current_teacher = self.current_teacher
        default_block.save()
        # "current_teacher" is now the only user with assigned blocks
        response = self.client.get(reverse('quests:approvals'))
        self.assertNotContains(response, 'My groups')

    def test_approvals__context_correct_tab_types(self):
        """ Checks each possible tab if it can be activated by accessing the tabs corresponding url
        """

        # SUBMITTED
        response = self.client.get(reverse('quests:approvals'))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].SUBMITTED)
        self.assertContains(response, 'class="active"')

        # APPROVED
        response = self.client.get(reverse('quests:approved'))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].APPROVED)
        self.assertContains(response, 'class="active"')

        # INPROGRESS
        response = self.client.get(reverse('quests:in_progress'))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].INPROGRESS)
        self.assertContains(response, 'class="active"')

        # FLAGGED
        response = self.client.get(reverse('quests:flagged'))
        self.assertEqual(response.context['view_type'], response.context['VIEW_TYPES'].FLAGGED)
        self.assertContains(response, 'class="active"')

    def test_approvals__each_quick_reply_box_carries_its_own_ids(self):
        """Every submission's reply box carries DOM ids of its own (#2685).

        Without that, the boxes are indistinguishable to a browser refilling the page after a
        reload, and a reply typed for one quest can be put back into another quest's box once
        the list has changed underneath.
        """
        submissions = [baker.make(QuestSubmission, quest=self.quest) for _ in range(3)]
        with patch(
            'quest_manager.views.QuestSubmission.objects.all_awaiting_approval',
            return_value=QuestSubmission.objects.filter(id__in=[s.id for s in submissions]),
        ):
            html = self.client.get(reverse('quests:submitted')).content.decode()

        self.assertNotIn('id="id_comment_text"', html)
        self.assertNotIn('id="id_award"', html)
        for submission in submissions:
            self.assertIn(f'id="id_quick_reply_{submission.id}_comment_text"', html)
            self.assertIn(f'id="id_quick_reply_{submission.id}_award"', html)

        # The field NAMES stay shared: that is what ApproveView reads the reply back from.
        self.assertEqual(html.count('name="comment_text"'), len(submissions))

    def test_approvals__a_posted_reply_is_not_echoed_into_every_box(self):
        """A reply posted to this page is not rendered back into any of the boxes (#2685).

        The same form renders once per row, so a form bound to request.POST puts whatever was
        posted into every submission's box at once.
        """
        submissions = [baker.make(QuestSubmission, quest=self.quest) for _ in range(3)]
        with patch(
            'quest_manager.views.QuestSubmission.objects.all_awaiting_approval',
            return_value=QuestSubmission.objects.filter(id__in=[s.id for s in submissions]),
        ):
            response = self.client.post(reverse('quests:submitted'), data={'comment_text': 'ECHOED-REPLY'})

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'ECHOED-REPLY')

    def test_approvals__quick_reply_boxes_do_not_autocomplete(self):
        """The reply boxes ask the browser not to remember what was typed in them (#2685).

        A reply is about one specific submission and is sent as soon as the teacher presses a
        button, so a browser refilling the box on a later load is never wanted here.
        """
        with patch(
            'quest_manager.views.QuestSubmission.objects.all_awaiting_approval',
            return_value=QuestSubmission.objects.filter(id=self.sub.id),
        ):
            html = self.client.get(reverse('quests:submitted')).content.decode()

        textareas = re.findall(r'<textarea[^>]*name="comment_text"[^>]*>', html)
        self.assertTrue(textareas, 'the page rendered no quick reply box')
        for textarea in textareas:
            self.assertIn('autocomplete="off"', textarea)

    def test_approvals__award_list_is_fetched_once_for_the_whole_page(self):
        """The page's queries do not grow with the number of submissions on it (#2685).

        Each row has its own form and every one of them offers the same award list. Building
        that list costs a prerequisite count per badge, so it is fetched once for the page and
        shared; a form left to fetch its own multiplies the page's queries by the number of
        rows (750 instead of 25, on a page of 30, when measured).
        """
        baker.make(Badge, _quantity=3)

        def queries_for(count):
            submissions = [baker.make(QuestSubmission, quest=self.quest) for _ in range(count)]
            ids = [s.id for s in submissions]
            with patch(
                'quest_manager.views.QuestSubmission.objects.all_awaiting_approval',
                return_value=QuestSubmission.objects.filter(id__in=ids),
            ):
                self.client.get(reverse('quests:submitted'))  # warm anything cached per process
                with CaptureQueriesContext(connection) as queries:
                    response = self.client.get(reverse('quests:submitted'))
            self.assertEqual(response.content.decode().count('name="comment_text"'), count)
            return len(queries)

        one_row = queries_for(1)
        many_rows = queries_for(8)
        # Some growth is expected: more rows mean more submissions, users and quests to render.
        # What must not happen is the award list being rebuilt per row, which is several
        # queries each and would put the difference far above this.
        self.assertLess(
            many_rows - one_row, one_row,
            f'queries grew from {one_row} to {many_rows} over 7 extra rows, which suggests the '
            'award list is being rebuilt for each one',
        )



class Is_staff_or_TA_test(ByteDeckTenantTestCase):
    """ Test is_staff_or_TA() test_func function """

    @classmethod
    def setUpTestData(cls):
        """Create a user shared across the tests."""
        cls.user = baker.make(User)

    def test_is_staff_or_TA___staff(self):
        """ User is staff, return True """
        from quest_manager.views import is_staff_or_TA

        self.user.is_staff = True
        self.assertTrue(is_staff_or_TA(self.user))

    def test_is_staff_or_TA___TA(self):
        """ User is TA returns True"""
        from quest_manager.views import is_staff_or_TA

        self.user.profile.is_TA = True
        self.assertTrue(is_staff_or_TA(self.user))

    def test_is_staff_or_TA___neither(self):
        """ User is not staff or TA, returns False """
        from quest_manager.views import is_staff_or_TA

        self.assertFalse(is_staff_or_TA(self.user))

    def test_is_staff_or_TA__anonymous(self):
        """ Anonymous user returns False"""
        from quest_manager.views import is_staff_or_TA

        self.assertFalse(is_staff_or_TA(AnonymousUser()))


class CommonDataViewTest(ByteDeckTenantTestCase):

    @classmethod
    def setUpTestData(cls):
        """Create a teacher and a CommonData instance shared across the tests."""
        cls.teacher = baker.make(User, is_staff=True)

        cls.cqi = baker.make(CommonData)

    def test_page_status_code__anonymous(self):
        """Anonymous users are redirected to login for all CommonData views."""
        self.assertRedirectsLogin("quest_manager:commonquestinfo_list")
        self.assertRedirectsLogin("quest_manager:commonquestinfo_create")
        self.assertRedirectsLogin("quest_manager:commonquestinfo_update", args=[self.cqi.pk])
        self.assertRedirectsLogin("quest_manager:commonquestinfo_delete", args=[self.cqi.pk])

    def test_page_status_code__student(self):
        """Students are forbidden (403) from all CommonData views."""
        stu = baker.make(User)
        self.client.force_login(stu)

        self.assert403("quest_manager:commonquestinfo_list")
        self.assert403("quest_manager:commonquestinfo_create")
        self.assert403("quest_manager:commonquestinfo_update", args=[self.cqi.pk])
        self.assert403("quest_manager:commonquestinfo_delete", args=[self.cqi.pk])

    def test_page_status_code__teacher(self):
        """Teachers can access all CommonData views (200)."""
        self.client.force_login(self.teacher)

        self.assert200("quest_manager:commonquestinfo_list")
        self.assert200("quest_manager:commonquestinfo_create")
        self.assert200("quest_manager:commonquestinfo_update", args=[self.cqi.pk])
        self.assert200("quest_manager:commonquestinfo_delete", args=[self.cqi.pk])

    def test_CommonDataList_view__lists_all(self):
        """
            Test if CommonData displays all CQI obj
        """
        baker.make(CommonData, _quantity=5)
        self.client.force_login(self.teacher)

        response = self.client.get(reverse("quest_manager:commonquestinfo_list"))
        object_list = response.context["object_list"]

        self.assertEqual(CommonData.objects.count(), len(object_list))

        for model_obj, ctx_obj in zip(CommonData.objects.all(), object_list):
            self.assertEqual(model_obj.pk, ctx_obj.pk)

    def test_CommonDataCreate_view__creates(self):
        """
            Test if CQI can be created using CreateView via form_data
        """
        self.client.force_login(self.teacher)

        response = self.client.post(reverse("quest_manager:commonquestinfo_create"), data=generate_form_data(CommonData))
        self.assertEqual(response.status_code, 302)

        self.assertEqual(CommonData.objects.count(), 2)

    def test_CommonDataUpdate_view__updates(self):
        """
            Test if CQI can be updated using UpdateView via form_data
        """
        self.client.force_login(self.teacher)
        old = baker.make(CommonData, title="old title")

        response = self.client.post(
            reverse("quest_manager:commonquestinfo_update", args=[old.pk]),
            data=generate_form_data(CommonData, title="new title", instructions=old.instructions)
        )
        self.assertEqual(response.status_code, 302)

        new = CommonData.objects.filter(pk=old.pk).first()
        self.assertTrue(new)
        self.assertNotEqual(new.title, old.title)
        self.assertEqual(new.instructions, old.instructions)

    def test_CommonDataDelete_view__deletes(self):
        """
            Test if CQI can be deleted using DeleteView
        """
        obj = baker.make(CommonData)
        self.assertNotEqual(CommonData.objects.count(), 1)
        self.client.force_login(self.teacher)

        response = self.client.post(reverse("quest_manager:commonquestinfo_delete", args=[obj.pk]))
        self.assertEqual(response.status_code, 302)

        self.assertEqual(CommonData.objects.count(), 1)


class QuestArchiveViewTest(ByteDeckTenantTestCase):
    @classmethod
    def setUpTestData(cls):
        """Create a staff user and two quests where Quest B has Quest A as a prerequisite."""
        cls.staff_user = User.objects.create_user(username='staff', is_staff=True)

        # Quest A: This quest will be used as a prerequisite for another quest (Quest B).
        # It should NOT be archivable.
        cls.quest_a = baker.make(Quest, name="Quest A", archived=False, published=True)

        # Quest B: This quest depends on Quest A (has it as a prerequisite),
        # but is not itself a prerequisite for anything. It SHOULD be archivable.
        cls.quest_b = baker.make(Quest, name="Quest B", archived=False, published=True)

        # Set up the prerequisite link: Quest B requires Quest A
        Prereq.add_simple_prereq(parent_object=cls.quest_b, prereq_object=cls.quest_a)

    def setUp(self):
        """Set up a tenant-aware test client and log in the staff user."""
        self.client.force_login(self.staff_user)

    def test_get_context__includes_prereq_of(self):
        """
        The archive view context should include 'prereq_of', showing which quests depend on this one.
        """
        url = reverse('quests:quest_archive', args=[self.quest_a.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        # Should include 'prereq_of' key in context
        self.assertIn('prereq_of', response.context)
        # Verifies the view uses the correct method to populate this value
        self.assertEqual(response.context['prereq_of'], self.quest_a.get_reliant_objects(active_only=False))

    def test_post__blocked_if_prerequisite(self):
        """
        Attempting to archive a quest that is used as a prerequisite
        should redirect to the quest detail page with an error message.
        """
        url = reverse('quests:quest_archive', args=[self.quest_a.id])  # Quest A is used as a prerequisite
        response = self.client.post(url)

        # Redirect back to the quest detail page because archiving is blocked
        self.assertRedirects(response, reverse('quests:quest_detail', args=[self.quest_a.id]))

        # Confirm an error message is shown explaining why archiving is not allowed
        messages = list(get_messages(response.wsgi_request))
        self.assertTrue(any("cannot archive this quest" in str(m) for m in messages))

    def test_post__archives_quest_and_deletes_submissions(self):
        """
        Posting to archive a quest that is not used as a prerequisite
        should archive the quest, delete its submissions, invalidate XP cache for related profiles,
        show a success message, and redirect to the archived quests page.
        """
        # Use quest_b which is archivable (not a prerequisite for others)
        quest_to_archive = self.quest_b

        # Create users and submissions tied to the quest to be archived
        user1 = baker.make(User)
        user2 = baker.make(User)

        submission1 = baker.make(QuestSubmission, quest=quest_to_archive, user=user1)
        submission2 = baker.make(QuestSubmission, quest=quest_to_archive, user=user2)

        profile1 = Profile.objects.get(user=user1)
        profile2 = Profile.objects.get(user=user2)

        url = reverse('quests:quest_archive', args=[quest_to_archive.id])

        # Patch xp_invalidate_cache to monitor calls without invoking real logic
        with patch.object(Profile, 'xp_invalidate_cache', autospec=True) as mock_xp_invalidate:
            response = self.client.post(url)

        quest_to_archive.refresh_from_db()
        self.assertTrue(quest_to_archive.archived)
        self.assertFalse(quest_to_archive.published)

        # Confirm submissions were deleted
        self.assertFalse(
            QuestSubmission._base_manager.filter(id=submission1.id).exists(),
            "submission1 should be deleted after archiving"
        )
        self.assertFalse(
            QuestSubmission._base_manager.filter(id=submission2.id).exists(),
            "submission2 should be deleted after archiving"
        )

        # xp_invalidate_cache should be called once per related profile
        self.assertEqual(mock_xp_invalidate.call_count, 2)
        calls = [call.args[0] for call in mock_xp_invalidate.call_args_list]
        self.assertIn(profile1, calls)
        self.assertIn(profile2, calls)

        # Check success message presence
        messages = list(get_messages(response.wsgi_request))
        self.assertTrue(any("has been archived" in str(m) for m in messages))

        # Confirm redirect to archived quests page
        self.assertRedirects(response, reverse('quests:archived'))

    def test_post__skips_submissions_whose_user_has_no_profile(self):
        """Archiving still completes when an affected user has no Profile.

        The XP-invalidation loop looks up each affected user's Profile. Every user
        normally has one, but a rare data inconsistency (e.g. the profile-delete
        signal's own user.delete() being swallowed on a TransactionManagementError,
        leaving a user with no profile) would make the lookup raise
        Profile.DoesNotExist. The loop catches that and moves on, so the archive
        finishes and the quest's submissions are still deleted.

        Profile.objects.get is patched to raise DoesNotExist because the orphaned
        state cannot be produced directly: deleting a Profile fires a post_delete
        signal that also deletes the User (and cascade-deletes the submission).
        """
        quest_to_archive = self.quest_b
        user = baker.make(User)
        submission = baker.make(QuestSubmission, quest=quest_to_archive, user=user)

        url = reverse('quests:quest_archive', args=[quest_to_archive.id])
        with patch('quest_manager.views.Profile.objects.get', side_effect=Profile.DoesNotExist):
            response = self.client.post(url)

        # The archive completed despite the affected user's missing Profile.
        quest_to_archive.refresh_from_db()
        self.assertTrue(quest_to_archive.archived)
        self.assertRedirects(response, reverse('quests:archived'))
        self.assertFalse(
            QuestSubmission._base_manager.filter(id=submission.id).exists(),
            "submission should still be deleted even though the user had no profile"
        )

    def test_get__already_archived_quest_returns_404(self):
        """The archive confirmation page 404s for an already-archived quest (#1856).

        QuestArchive is a DetailView whose default queryset excludes archived quests,
        so there is nothing left to confirm-archive once a quest is archived.
        """
        archived_quest = baker.make(Quest, name="Already Archived", archived=True)
        url = reverse('quests:quest_archive', args=[archived_quest.id])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_post__already_archived_quest_returns_404(self):
        """Posting to archive an already-archived quest 404s instead of re-running the
        archive logic (#1856).

        Archiving is effectively a no-op once a quest is archived; because the view's
        default queryset excludes archived quests, the object lookup 404s and the
        submission-deletion/XP-invalidation side effects never run a second time.
        """
        archived_quest = baker.make(Quest, name="Already Archived", archived=True)
        url = reverse('quests:quest_archive', args=[archived_quest.id])
        self.assertEqual(self.client.post(url).status_code, 404)

    def test_post__nonexistent_quest_returns_404(self):
        """Posting to archive a quest id that does not exist 404s cleanly rather than
        raising an unhandled exception (#1856).
        """
        nonexistent_id = 9999999
        self.assertFalse(Quest.objects.all_including_archived().filter(id=nonexistent_id).exists())
        url = reverse('quests:quest_archive', args=[nonexistent_id])
        self.assertEqual(self.client.post(url).status_code, 404)

    def test_unarchive__get_is_rejected_and_leaves_the_quest_archived(self):
        """Unarchiving changes the quest, so it must not happen on a GET (#2383). The button in
        the template already posts; this closes the url itself."""
        archived_quest = baker.make(Quest, archived=True)

        self.assert405('quests:unarchive', args=[archived_quest.id])

        archived_quest.refresh_from_db()
        self.assertTrue(archived_quest.archived)

    def test_post__message_links_to_the_archived_quest(self):
        """The archive message names the quest as a working link.

        Messages are escaped by default (#2498), so this one has to build its anchor
        safely to still arrive as a link rather than as literal tags.
        """
        response = self.client.post(reverse('quests:quest_archive', args=[self.quest_b.id]), follow=True)

        self.assertContains(response, f'<a href="{self.quest_b.get_absolute_url()}">Quest B</a>')

    def test_post__escapes_markup_in_the_archived_quests_name(self):
        """A quest whose name contains markup is named as text in the archive message (#2498)."""
        quest = baker.make(Quest, name='Quest <script>alert(1)</script>', archived=False, published=True)

        response = self.client.post(reverse('quests:quest_archive', args=[quest.id]), follow=True)

        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertNotContains(response, '<script>alert(1)</script>')

    def test_unarchive__message_links_to_the_unarchived_quest(self):
        """The unarchive message names the quest as a working link, for the same reason
        the archive message does (#2498).
        """
        archived_quest = baker.make(Quest, name='Archived Quest', archived=True)

        response = self.client.post(reverse('quests:unarchive', args=[archived_quest.id]), follow=True)

        self.assertContains(response, f'<a href="{archived_quest.get_absolute_url()}">Archived Quest</a>')

    def test_unarchive__nonexistent_quest_returns_404(self):
        """Unarchiving a quest id that does not exist 404s cleanly (#1856).

        The view previously looked the quest up with ``QuerySet.get()``, which raised
        ``Quest.DoesNotExist`` for a bad id and surfaced as an unhandled 500; it now
        uses ``get_object_or_404``.
        """
        nonexistent_id = 9999999
        self.assertFalse(Quest.objects.all_including_archived().filter(id=nonexistent_id).exists())
        url = reverse('quests:unarchive', args=[nonexistent_id])
        self.assertEqual(self.client.post(url).status_code, 404)


class DeleteDraftAttachmentViewTests(ByteDeckTenantTestCase):
    """Removing a file a student attached to their own draft submission.

    A file input cannot unchoose one file, and choosing again adds to what is stored rather
    than replacing it, so without this a student who attaches the wrong file submits it.
    """

    def setUp(self):
        """Give a student an in-progress submission holding one attached file."""
        self.student = baker.make(User)
        self.semester = baker.make(Semester)
        self.submission = self.draft_submission(self.student)
        self.document = self.attach(self.submission, "wrong-file.png")
        self.client.force_login(self.student)

    def draft_submission(self, user):
        """Start a new in-progress submission, on a quest of its own so two of them never
        collide on the one-in-progress-per-quest-per-semester constraint (#1345).

        Args:
            user: the student the submission belongs to.

        Returns:
            QuestSubmission: the submission, with its draft comment already set.
        """
        submission = baker.make(QuestSubmission, user=user, quest=baker.make(Quest, xp=5),
                                semester=self.semester, is_completed=False)
        submission.draft_comment = Comment.objects.create_comment(
            user=user, path=submission.get_absolute_url(), text="", target=None)
        submission.save()
        return submission

    def attach(self, submission, name):
        """Attach a file to a submission's draft comment, as a draft save or a failed submit
        would.

        Args:
            submission: the submission whose draft comment holds the file.
            name: the file name to store it under.

        Returns:
            Document: the row holding the stored file.
        """
        document = Document(comment=submission.draft_comment)
        document.docfile.save(name, ContentFile(b"file_content"), save=True)
        return document

    def delete(self, document_id):
        """POST the removal of one attachment, as the page's script does.

        Args:
            document_id: pk of the Document to remove, valid or not.

        Returns:
            HttpResponse: what the view answered, for the caller to assert on.
        """
        return self.client.post(
            reverse('quests:ajax_delete_draft_attachment', args=[document_id]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

    def test_ajax_delete_draft_attachment__removes_the_file_from_the_draft(self):
        """The student's own draft attachment goes, and the response carries the list as it now
        stands so the page can render it without a reload."""
        response = self.delete(self.document.id)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Document.objects.filter(pk=self.document.pk).exists())
        self.assertEqual(self.submission.draft_comment.document_set.count(), 0)
        self.assertNotIn("wrong-file", response.json()['draft_attachments_html'])

    def test_ajax_delete_draft_attachment__deletes_the_stored_file_too(self):
        """The upload is deleted from storage, not just its row. Django has not deleted a
        FileField's storage on row delete since 1.3, so dropping the row alone would leave the
        file on disk with nothing in the database naming it (#2574).

        The delete is registered with transaction.on_commit, so it runs only once the row is
        really gone; captureOnCommitCallbacks runs it here, where the test's own transaction
        would otherwise hold it forever.
        """
        storage, path = self.document.docfile.storage, self.document.docfile.name
        self.assertTrue(storage.exists(path))

        with self.captureOnCommitCallbacks(execute=True):
            self.delete(self.document.id)

        self.assertFalse(storage.exists(path))

    def test_ajax_delete_draft_attachment__keeps_the_file_if_the_row_is_not_committed(self):
        """A file is never destroyed while its row could still come back. The removal is
        registered for after the commit, so a transaction that rolls back leaves the pair
        consistent: the student keeps an attachment they can still open, rather than a row
        pointing at a file that no longer exists and cannot be recovered."""
        storage, path = self.document.docfile.storage, self.document.docfile.name

        # the callbacks are captured and deliberately not run, standing in for a transaction
        # that never commits
        with self.captureOnCommitCallbacks() as callbacks:
            self.delete(self.document.id)

        self.assertEqual(len(callbacks), 1, "the storage delete was not deferred to the commit")
        self.assertTrue(storage.exists(path))

    def test_ajax_delete_draft_attachment__leaves_the_drafts_other_files_alone(self):
        """Only the file named in the request goes; anything else attached to the same draft
        stays, and comes back in the refreshed list."""
        kept = self.attach(self.submission, "keep-this.png")

        response = self.delete(self.document.id)

        self.assertQuerySetEqual(self.submission.draft_comment.document_set.all(), [kept])
        self.assertIn("keep-this", response.json()['draft_attachments_html'])

    def test_ajax_delete_draft_attachment__a_replacement_joins_the_other_files_at_a_new_address(self):
        """A student removes the stylesheet their page links to and attaches a corrected one. The
        rest of the draft's files move to a new folder, and the replacement joins them there: still
        beside the page (#2861), but not at the removed file's address, which the CDN can go on
        serving for up to a day (#2805)."""
        page = self.attach(self.submission, "index.html")
        stylesheet = self.attach(self.submission, "style.css")
        removed_address = stylesheet.docfile.name
        self.assertEqual(posixpath.dirname(removed_address), posixpath.dirname(page.docfile.name))

        with self.captureOnCommitCallbacks(execute=True):
            self.delete(stylesheet.id)
        replacement = self.attach(self.submission, "style.css")

        page.refresh_from_db()
        self.assertEqual(posixpath.dirname(replacement.docfile.name), posixpath.dirname(page.docfile.name))
        self.assertNotEqual(replacement.docfile.name, removed_address)
        self.assertEqual(posixpath.basename(replacement.docfile.name), "style.css")

    def test_ajax_delete_draft_attachment__another_students_attachment_is_404(self):
        """A student can only remove their own files: the document has to hang off a draft of
        one of the requester's own submissions."""
        someone_else = self.draft_submission(baker.make(User))
        their_document = self.attach(someone_else, "not-yours.png")

        response = self.delete(their_document.id)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Document.objects.filter(pk=their_document.pk).exists())

    def test_ajax_delete_draft_attachment__published_attachment_is_404(self):
        """Once the quest is submitted its files cannot be removed this way. Completing publishes
        the draft comment and clears the field, so the document no longer hangs off any draft."""
        with patch('profile_manager.models.Profile.current_teachers', return_value=[]):
            self.submission.mark_completed()

        response = self.delete(self.document.id)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())

    def test_ajax_delete_draft_attachment__attachment_on_no_comment_at_all_is_404(self):
        """A Document with no comment belongs to no draft. Its NULL must not be matched against
        the NULL draft_comment of the requester's own submissions, which would make every
        commentless document theirs to delete."""
        baker.make(QuestSubmission, user=self.student, quest=baker.make(Quest, xp=5),
                   semester=self.semester, draft_comment=None)
        orphan = Document(comment=None)
        orphan.docfile.save("orphan.png", ContentFile(b"file_content"), save=True)

        response = self.delete(orphan.id)

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Document.objects.filter(pk=orphan.pk).exists())

    def test_ajax_delete_draft_attachment__unknown_document_is_404(self):
        """A document id that does not exist 404s rather than erroring."""
        self.assertEqual(self.delete(0).status_code, 404)

    def test_ajax_delete_draft_attachment__get_is_not_allowed(self):
        """Removing a file is a POST. A plain GET must not delete anything, so a link followed by
        a prefetch or a preview cannot destroy a student's upload (the mistake behind #2693)."""
        response = self.client.get(
            reverse('quests:ajax_delete_draft_attachment', args=[self.document.id]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 405)
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())

    def test_ajax_delete_draft_attachment__non_ajax_post_is_refused(self):
        """Only the page's own script reaches this view, matching the other draft endpoints."""
        response = self.client.post(reverse('quests:ajax_delete_draft_attachment', args=[self.document.id]))

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())

    def test_submission__lists_each_draft_attachment_with_a_button_to_remove_it(self):
        """The student's own submission page shows the attached files, each with the control that
        removes it, which is what the script binds its click to."""
        response = self.client.get(self.submission.get_absolute_url())

        self.assertContains(response, "wrong-file")
        # an item of the bulleted list a posted comment lists its files in (#2752), above the
        # button that adds more (#2749)
        self.assertContains(response, '<ul class="file-links">')
        self.assertContains(response, '<li class="file-link">')
        self.assertContains(
            response,
            f'data-delete-url="{reverse("quests:ajax_delete_draft_attachment", args=[self.document.id])}"',
        )

    def test_submission__attaching_is_one_control_holding_the_files_and_the_button(self):
        """The files and the way to add one sit together as one form group, and the file input is
        reached through a button: a bare one stands beside the browser's "No file chosen", which
        says nothing once a chosen file is stored and listed straight away (#2749)."""
        response = self.client.get(self.submission.get_absolute_url())

        self.assertContains(response, 'class="form-group bt-attachments"')
        self.assertContains(response, 'Choose files')
        # the input is still on the form, for the picker the button opens and for the POST
        self.assertContains(response, 'name="attachments"')

    def test_submission__attachments_are_inset_like_the_fields_around_them(self):
        """The attachments' form group carries the id crispy gives a field's, which the form's
        rule for insetting its fields (custom_common.css, `.panel-summernote #div_id_attachments`)
        keys on, so the files and the button line up with the other fields rather than running
        to the form's edges."""
        response = self.client.get(self.submission.get_absolute_url())

        soup = BeautifulSoup(response.content, 'html.parser')
        group = soup.select_one('.panel-summernote #div_id_attachments')
        self.assertIsNotNone(group)
        self.assertIn('bt-attachments', group['class'])

    def test_submission__removing_an_attachment_asks_no_confirmation(self):
        """Removing one of your own draft's files takes the one click (#2749). The file was
        just attached by the student themselves and re-attaching it is a couple of clicks, so
        a dialog on every removal costs more than the mistake it guards against. The button's
        tooltip is what says the file goes for good."""
        response = self.client.get(self.submission.get_absolute_url())

        self.assertContains(response, 'class="btn btn-default btn-xs pull-right draft-attachment-delete"')
        self.assertNotContains(response, 'window.confirm(')

    def test_submission__choosing_a_file_saves_the_draft_at_once(self):
        """Choosing a file starts the draft save itself. A file is in the attached-files list
        only once it is stored, and only a stored file has a button to remove it, so a student
        left waiting on the next autosave can neither see what they chose nor drop it again
        for up to a minute (#2749)."""
        response = self.client.get(self.submission.get_absolute_url())

        self.assertContains(response, """$('#submission-main-form input[type="file"]').on('change'""")
        # a handler that saves nothing would satisfy the line above on its own
        self.assertContains(response, "if (submitting || save_draft(true)) return;")

    def test_submission__a_file_too_large_to_upload_is_refused_before_it_is_sent(self):
        """The page loads the browser's size check with the most one upload can carry, and the
        attachments input carries its own 16 MB limit, so a file over either is refused as it is
        chosen: before the draft save sends it to be turned away, or to nginx's bare 413 page
        (#783)."""
        response = self.client.get(self.submission.get_absolute_url())

        self.assertContains(
            response,
            f'upload-size-check.js?v=1.0" data-max-request-size="{settings.MAX_UPLOAD_REQUEST_SIZE}"',
        )
        soup = BeautifulSoup(response.content, 'html.parser')
        self.assertEqual(soup.select_one('input[name="attachments"]')['data-max-size'], '16777216')

    def test_submission__staff_viewing_a_students_submission_get_no_remove_buttons(self):
        """The buttons belong to the student whose draft it is. Staff marking the submission post
        to the approve view instead, where their own files are handled separately."""
        self.client.force_login(baker.make(User, is_staff=True))

        response = self.client.get(self.submission.get_absolute_url())

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'class="draft-attachment-delete"')

    def test_submission__staff_can_remove_files_from_a_draft_of_their_own(self):
        """Owning the draft is the whole boundary, so a teacher working through a quest of their
        own removes their own attachments like any other student would. Staff see the marking
        form rather than the submit button, but the draft below it is still theirs."""
        teacher = baker.make(User, is_staff=True)
        their_submission = self.draft_submission(teacher)
        their_document = self.attach(their_submission, "my-own-draft.png")
        self.client.force_login(teacher)

        response = self.client.get(their_submission.get_absolute_url())
        self.assertContains(
            response,
            f'data-delete-url="{reverse("quests:ajax_delete_draft_attachment", args=[their_document.id])}"',
        )

        self.assertEqual(self.delete(their_document.id).status_code, 200)
        self.assertFalse(Document.objects.filter(pk=their_document.pk).exists())

    def test_ajax_save_draft__a_newly_attached_file_arrives_with_its_remove_button(self):
        """A file stored by a draft save comes back in the refreshed list, so it can be removed
        straight away rather than only after a reload: choosing the wrong file and saving the
        draft is exactly when a student wants it gone."""
        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data={
                'submission_id': self.submission.id,
                'attachments': SimpleUploadedFile("second-file.png", b"file_content", content_type="image/png"),
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        added = self.submission.draft_comment.document_set.get(docfile__contains="second-file")
        html = response.json()['draft_attachments_html']
        self.assertIn("second-file", html)
        self.assertIn(reverse('quests:ajax_delete_draft_attachment', args=[added.id]), html)

    def test_ajax_save_draft__a_rejected_file_leaves_the_list_out(self):
        """A file too big to store changes nothing about what is attached, so the response says
        nothing about the list: replacing it with an unchanged copy would present the rejection
        as though something had been saved."""
        too_big = SimpleUploadedFile("huge.png", b"x" * (16777216 + 1), content_type="image/png")

        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data={'submission_id': self.submission.id, 'attachments': too_big},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.json()['saved_attachments'], [])
        self.assertIn('attachments', response.json()['file_errors'])
        self.assertNotIn('draft_attachments_html', response.json())

    def test_ajax_save_draft__a_draft_save_with_no_files_leaves_the_list_out(self):
        """Nothing was attached, so nothing about the list changed and the response says nothing
        about it: the page keeps what it is already showing."""
        response = self.client.post(
            reverse('quests:ajax_save_draft'),
            data={'submission_id': self.submission.id, 'comment': "just typing"},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertNotIn('draft_attachments_html', response.json())


class BlockingQuestNoticeTests(ByteDeckTenantTestCase):
    """The Available tab saying which quest is holding the others back.

    While a blocking quest is open to a student the tab shows only blocking quests, so every
    other quest they qualify for is missing from it. Without a word on the page, that reads as the
    tab losing their quests (#2729).
    """

    def setUp(self):
        """A student registered this semester with one ordinary quest available to them."""
        self.teacher = baker.make(User, is_staff=True)
        self.student = baker.make(User)
        baker.make('courses.CourseStudent', user=self.student,
                   course=baker.make('courses.Course'), semester=SiteConfig.get().active_semester)
        self.quest = baker.make(Quest, name="Ordinary quest", blocking=False)
        self.client.force_login(self.student)

    def available_tab(self):
        """Load the Available tab as the signed-in user.

        Returns:
            HttpResponse: the rendered quest list.
        """
        return self.client.get(reverse('quests:quests'))

    def test_quest_list__no_notice_when_nothing_is_blocking(self):
        """The ordinary tab says nothing about holds, so the notice cannot become wallpaper."""
        response = self.available_tab()

        self.assertContains(response, "Ordinary quest")
        self.assertNotContains(response, "Your other quests are on hold")

    def test_quest_list__names_the_blocking_quest_that_is_available(self):
        """A blocking quest available to the student takes every other quest out of the tab, so
        the tab names it and links to it."""
        blocker = baker.make(Quest, name="Read this first", blocking=True)

        response = self.available_tab()

        self.assertContains(response, "Your other quests are on hold until you finish")
        self.assertContains(response, blocker.get_absolute_url())
        self.assertContains(response, "Read this first")
        self.assertNotContains(response, "Ordinary quest")  # the quest the block is hiding

    def test_quest_list__names_a_blocking_quest_the_student_has_in_progress(self):
        """A blocking quest already started blocks the tab the same way, and is the harsher case:
        it is not in the tab either, so without the notice the tab is simply empty."""
        blocker = baker.make(Quest, name="Finish this first", blocking=True)
        QuestSubmission.objects.create_submission(self.student, blocker)

        response = self.available_tab()

        self.assertContains(response, "Your other quests are on hold until you finish")
        self.assertContains(response, "Finish this first")

    def test_quest_list__names_every_blocking_quest(self):
        """Two of them are both named, so finishing one does not leave the student wondering why
        their quests are still missing."""
        baker.make(Quest, name="Read this first", blocking=True)
        baker.make(Quest, name="Then read this", blocking=True)

        response = self.available_tab()

        self.assertContains(response, "Read this first")
        self.assertContains(response, "Then read this")
        self.assertContains(response, "they are done")

    def test_quest_list__reads_as_one_quest_when_only_one_blocks(self):
        """One blocking quest is spoken of in the singular."""
        baker.make(Quest, name="Read this first", blocking=True)

        response = self.available_tab()

        self.assertContains(response, "it is done")

    def test_quest_list__the_generic_empty_message_gives_way_to_the_notice(self):
        """A blocking quest in progress empties the tab, and the notice explains it, so the
        generic "no new quests available" line is not shown alongside saying something else."""
        QuestSubmission.objects.create_submission(self.student, baker.make(Quest, blocking=True))

        response = self.available_tab()

        self.assertContains(response, "Your other quests are on hold until you finish")
        self.assertNotContains(response, "You have no new quests available")

    def test_quest_list__a_blocking_quest_carries_the_hand_icon_in_its_row(self):
        """The row's status icons say what the quest is, and a blocking one is marked with a
        raised hand, the same symbol the notice above the list uses, rather than a warning
        triangle that reads as any other caution."""
        baker.make(Quest, name="Read this first", blocking=True)

        response = self.available_tab()

        # the row's own icon markup, which the notice above the list does not use, so this
        # cannot be satisfied by the notice's copy of the same symbol
        self.assertContains(response, "icon-spacing fa fa-fw fa-hand-paper-o")
        self.assertContains(response, "Blocking: all other quests are on hold until this one is finished.")

    def test_quest_list__an_ordinary_quest_carries_no_hand_icon(self):
        """Only a blocking quest is marked, so the icon means something when it is there."""
        response = self.available_tab()

        self.assertContains(response, "Ordinary quest")
        self.assertNotContains(response, "fa-hand-paper-o")

    def test_quest_list__staff_see_no_notice(self):
        """Staff see every published quest rather than an availability-filtered list, so nothing
        is being held back from them and the notice would be untrue."""
        baker.make(Quest, name="Read this first", blocking=True)
        self.client.force_login(self.teacher)

        response = self.available_tab()

        self.assertNotContains(response, "Your other quests are on hold")

    def test_quest_list__a_student_with_no_current_course_sees_no_notice(self):
        """Without a course the tab is built by get_available_without_course(), which does not
        block at all, so nothing is being held back."""
        baker.make(Quest, name="Read this first", blocking=True, available_outside_course=True)
        self.client.force_login(baker.make(User))

        response = self.available_tab()

        self.assertNotContains(response, "Your other quests are on hold")


class BlockingQuestStartTests(ByteDeckTenantTestCase):
    """A quest a blocking quest is holding back cannot be started, and its page says why.

    The Available tab and the quest's own page answer from one rule, so a quest the tab leaves out
    is not handed over by the quest map either. A list that looks empty next to quests that still
    open is what a stale prerequisite cache looks like from the outside, so both refuse it, and
    both name the quest in the way (#2729).
    """

    def setUp(self):
        """A student registered this semester, one ordinary quest, and one blocking quest."""
        self.student = baker.make(User)
        baker.make('courses.CourseStudent', user=self.student,
                   course=baker.make('courses.Course'), semester=SiteConfig.get().active_semester)
        self.quest = baker.make(Quest, name="Ordinary quest")
        self.blocker = baker.make(Quest, name="Read this first", blocking=True)
        self.client.force_login(self.student)

    def test_detail__says_which_quest_is_holding_this_one_back(self):
        """The student does qualify for this quest, so the page names the quest in the way rather
        than the prerequisites line, which would send them looking for a prerequisite they have."""
        response = self.client.get(reverse('quests:quest_detail', args=[self.quest.id]))

        self.assertContains(response, "This quest is on hold until you finish")
        self.assertContains(response, self.blocker.get_absolute_url())
        self.assertContains(response, "Read this first")
        self.assertNotContains(response, "You do not yet meet the prerequisites")

    def test_detail__an_unmet_prerequisite_still_says_so(self):
        """A quest the student does not qualify for keeps the prerequisites line even while a
        blocking quest is open to them: telling them it is merely on hold would be untrue."""
        self.quest.add_simple_prereqs([baker.make(Quest, name="Do this one first")])

        response = self.client.get(reverse('quests:quest_detail', args=[self.quest.id]))

        self.assertContains(response, "You do not yet meet the prerequisites")
        self.assertNotContains(response, "This quest is on hold until you finish")

    def test_detail__the_blocking_quest_itself_opens_normally(self):
        """The one quest the student is meant to get on with is not held back by itself."""
        response = self.client.get(reverse('quests:quest_detail', args=[self.blocker.id]))

        self.assertNotContains(response, "This quest is on hold until you finish")
        self.assertNotContains(response, "You do not yet meet the prerequisites")

    def test_start__is_refused_and_names_the_blocking_quest(self):
        """Following a quest map link to a held-back quest lands on the quest with the reason,
        rather than a 404 that says nothing, and starts nothing."""
        response = self.client.get(reverse('quests:start', args=[self.quest.id]), follow=True)

        self.assertRedirects(response, self.quest.get_absolute_url())
        self.assertContains(response, "is on hold until you finish")
        self.assertContains(response, "Read this first")
        self.assertFalse(QuestSubmission.objects.filter(user=self.student, quest=self.quest).exists())

    def test_start__message_links_the_quest_and_the_one_holding_it_back(self):
        """The quest held back and the blocking quest to finish first are both linked (#2808)."""
        response = self.client.get(reverse('quests:start', args=[self.quest.id]))

        messages = [message.message for message in get_messages(response.wsgi_request)]
        self.assertIn(
            f'<strong><a href="{self.quest.get_absolute_url()}">{self.quest.name}</a></strong> is on hold until you '
            f'finish <a href="{self.blocker.get_absolute_url()}">{self.blocker.name}</a>.',
            messages,
        )

    def test_start__the_blocking_quest_itself_can_be_started(self):
        """What the student is being sent to do, so the block cannot trap them with nothing to do."""
        self.client.get(reverse('quests:start', args=[self.blocker.id]))

        self.assertTrue(QuestSubmission.objects.filter(user=self.student, quest=self.blocker).exists())

    def test_start__is_refused_while_the_blocking_quest_is_in_progress(self):
        """Starting the blocking quest does not release the others, so neither does the map link."""
        QuestSubmission.objects.create_submission(self.student, self.blocker)

        response = self.client.get(reverse('quests:start', args=[self.quest.id]), follow=True)

        self.assertRedirects(response, self.quest.get_absolute_url())
        self.assertFalse(QuestSubmission.objects.filter(user=self.student, quest=self.quest).exists())


class DuplicateDraftAttachmentTests(ByteDeckTenantTestCase):
    """The same file reaching the server twice must not be stored, and shown to the teacher, twice.

    The page clears a file input only when a draft save comes back successfully, so a save whose
    response the browser never saw (a dropped connection part-way through a photo upload, where
    the server stored the file all the same) leaves that file in the input and the next autosave
    sends it again (#2720).
    """

    def setUp(self):
        """Give a student an in-progress submission with a draft comment and nothing attached."""
        self.student = baker.make(User)
        self.semester = baker.make(Semester)
        self.submission = baker.make(
            QuestSubmission, user=self.student, quest=baker.make(Quest, xp=5),
            semester=self.semester, is_completed=False,
        )
        self.submission.draft_comment = Comment.objects.create_comment(
            user=self.student, path=self.submission.get_absolute_url(), text="", target=None)
        self.submission.save()
        self.client.force_login(self.student)

    def save_draft(self, upload):
        """Autosave the draft with one chosen file, as the page's script does.

        Args:
            upload: the file to send. A fresh object each time, since a browser re-reads the
                file from disk on each attempt rather than replaying a consumed upload.

        Returns:
            HttpResponse: what the view answered.
        """
        return self.client.post(
            reverse('quests:ajax_save_draft'),
            data={'submission_id': self.submission.id, 'attachments': upload},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

    def test_ajax_save_draft__the_same_file_sent_twice_is_stored_once(self):
        """A retried draft save re-sends the file still sitting in the input; the draft ends up
        holding it once, not twice (#2720)."""
        for _ in range(2):
            self.save_draft(SimpleUploadedFile("my-work.png", b"file_content", content_type="image/png"))

        documents = self.submission.draft_comment.document_set.all()
        self.assertEqual(documents.count(), 1, [document.docfile.name for document in documents])

    def test_ajax_save_draft__a_file_storage_renames_sent_twice_is_stored_once(self):
        """A retried draft save holds one copy of a file whose name storage changes, such as a
        recording named with spaces, stored with underscores in their place (#2833)."""
        for _ in range(2):
            self.save_draft(SimpleUploadedFile("Recording 2026-10-02 105801.mp4", b"file_content", content_type="video/mp4"))

        documents = self.submission.draft_comment.document_set.all()
        self.assertEqual(documents.count(), 1, [document.docfile.name for document in documents])

    def test_ajax_save_draft__a_different_file_of_the_same_name_is_still_stored(self):
        """Only a file the draft already holds is skipped. A student replacing their work with a
        corrected version of the same name still gets it attached, so nothing is dropped
        silently."""
        self.save_draft(SimpleUploadedFile("my-work.png", b"first version", content_type="image/png"))
        self.save_draft(SimpleUploadedFile("my-work.png", b"a longer, corrected version", content_type="image/png"))

        self.assertEqual(self.submission.draft_comment.document_set.count(), 2)

    def test_ajax_save_draft__locks_the_submission_before_it_reads_the_drafts_files(self):
        """The submission row is locked before the draft's files are read, and only that row.

        A large file keeps the save carrying it busy for a while, and a student who presses
        Submit meanwhile sends the same file again with the submit. The submit takes this row's
        lock, so the save taking it too is what makes the later of the two wait and then find
        the earlier one's copy, where both would otherwise find none and store one each (#2804).
        """
        with CaptureQueriesContext(connection) as queries:
            self.save_draft(SimpleUploadedFile("my-work.png", b"file_content", content_type="image/png"))

        statements = [query['sql'] for query in queries]
        locks = [index for index, sql in enumerate(statements) if 'FOR UPDATE' in sql]
        reads_of_files = [index for index, sql in enumerate(statements) if 'FROM "comments_document"' in sql]

        self.assertEqual(len(locks), 1, 'the submission is locked exactly once')
        self.assertIn('FOR UPDATE OF "quest_manager_questsubmission"', statements[locks[0]])
        self.assertTrue(reads_of_files, 'the draft files were read')
        self.assertLess(locks[0], reads_of_files[0], 'the lock is taken before the files are read')
        self.assertEqual(self.submission.draft_comment.document_set.count(), 1)

    def test_complete__a_file_already_on_the_draft_is_not_attached_again(self):
        """Choosing a file the draft already holds and then submitting publishes one copy of it,
        not two: the submit path attaches through the same helper the draft save uses (#2720)."""
        self.save_draft(SimpleUploadedFile("my-work.png", b"file_content", content_type="image/png"))

        with patch('profile_manager.models.Profile.current_teachers', return_value=[]):
            self.client.post(
                reverse('quests:complete', args=[self.submission.id]),
                data={
                    'complete': True,
                    'comment_text': "<p>here it is</p>",
                    'attachments': SimpleUploadedFile("my-work.png", b"file_content", content_type="image/png"),
                },
            )

        self.submission.refresh_from_db()
        self.assertTrue(self.submission.is_completed)
        published = Comment.objects.all_with_target_object(self.submission)
        self.assertEqual(sum(comment.document_set.count() for comment in published), 1)

    def test_complete__a_file_storage_renames_is_not_attached_again(self):
        """A recording named with spaces, already on the draft and sent again with the submit,
        publishes one copy, stored with underscores for its spaces. A large file is still on its
        way to the draft when a student presses Submit, so the submit carries it too (#2833)."""
        name = "Recording 2026-10-02 105801.mp4"
        self.save_draft(SimpleUploadedFile(name, b"file_content", content_type="video/mp4"))

        with patch('profile_manager.models.Profile.current_teachers', return_value=[]):
            self.client.post(
                reverse('quests:complete', args=[self.submission.id]),
                data={
                    'complete': True,
                    'comment_text': "<p>here it is</p>",
                    'attachments': SimpleUploadedFile(name, b"file_content", content_type="video/mp4"),
                },
            )

        self.submission.refresh_from_db()
        self.assertTrue(self.submission.is_completed)
        published = Comment.objects.all_with_target_object(self.submission)
        self.assertEqual(
            [document.docfile.name.rsplit('/', 1)[-1] for comment in published for document in comment.document_set.all()],
            ["Recording_2026-10-02_105801.mp4"],
        )

    def test_complete__a_file_not_yet_on_the_draft_is_attached(self):
        """A file chosen only at submit time still publishes with the comment: skipping applies to
        what the draft already holds, not to everything."""
        with patch('profile_manager.models.Profile.current_teachers', return_value=[]):
            self.client.post(
                reverse('quests:complete', args=[self.submission.id]),
                data={
                    'complete': True,
                    'comment_text': "<p>here it is</p>",
                    'attachments': SimpleUploadedFile("only-at-submit.png", b"file_content", content_type="image/png"),
                },
            )

        published = Comment.objects.all_with_target_object(self.submission)
        self.assertEqual(sum(comment.document_set.count() for comment in published), 1)


class SubmissionXPCourseTests(ByteDeckTenantTestCase):
    """What a student chose when handing a quest in is listed under the comment they handed it
    in with (#2757).

    A student in several courses is asked which of them a quest should count toward (issue
    #2440), and a quest can let them say how much XP it is worth. Both answers are written into
    the comment the quest is handed in with, one above the other, so each hand-in keeps the
    choices it was made with: a quest returned and handed in again shows the new ones under the
    new comment, and the teacher approving it reads them with the work.
    """

    def setUp(self):
        """A student in two courses, logged in, with a quest in progress."""
        self.teacher = baker.make(User, is_staff=True)
        self.student = baker.make(User)
        self.semester = SiteConfig.get().active_semester
        self.pottery = baker.make('courses.Course', title='Pottery')
        self.welding = baker.make('courses.Course', title='Welding')
        self.registrations = {
            course: baker.make('courses.CourseStudent', user=self.student, course=course,
                               block=baker.make('courses.Block'), semester=self.semester)
            for course in (self.pottery, self.welding)
        }
        self.submission = baker.make(
            QuestSubmission, user=self.student, quest=baker.make(Quest, xp=5),
            semester=self.semester, draft_comment=baker.make(Comment, text='draft'),
        )
        self.client.force_login(self.student)

    def let_students_enter_xp(self):
        """Make the quest one the student says the XP of, as they hand it in."""
        self.submission.quest.xp_can_be_entered_by_students = True
        self.submission.quest.save()

    def hand_in(self, course, button='complete', **data):
        """Post the submission form as the student, choosing `course` for the XP.

        Args:
            course (Course | None): the course picked, which posts the student's registration in
                it, or None for "Split evenly between my courses", which posts an empty value.
            button (str): which of the form's buttons is pressed: "complete" hands the quest in,
                "comment" adds to work already handed in.
            **data: more form fields, e.g. xp_requested.

        Returns:
            HttpResponse: the view's redirect.
        """
        return self.client.post(
            reverse('quests:complete', args=[self.submission.id]),
            data={button: True, 'comment_text': 'my work', 'registration': self.registrations[course].pk if course else '', **data},
        )

    def newest_comment_text(self):
        """The text of the comment most recently published on the submission.

        Returns:
            str: the stored comment HTML.
        """
        return Comment.objects.all_with_target_object(self.submission).order_by('-id').first().text

    def test_complete__lists_the_course_under_the_comment(self):
        """The course the student chose is written under the comment they handed the quest in with."""
        self.hand_in(self.welding)

        self.assertIn('<ul class="comment-details"><li><b>XP counts toward: Welding</b></li></ul>', self.newest_comment_text())

    def test_complete__lists_the_choices_below_a_rule_apart_from_the_comment(self):
        """The choices follow the student's own words below a rule, outside their paragraph, so
        they read as details of the hand-in rather than as part of what the student wrote (#2752)."""
        self.hand_in(self.welding)

        self.assertEqual(
            self.newest_comment_text(),
            '<p>my work</p><hr class="tighter"/>'
            '<ul class="comment-details"><li><b>XP counts toward: Welding</b></li></ul>',
        )

    def test_complete__lists_an_even_split_under_the_comment(self):
        """Choosing to split the XP evenly is a choice too, and is written down the same way."""
        self.hand_in(None)

        self.assertIn('<li><b>XP split evenly between my courses</b></li>', self.newest_comment_text())

    def test_complete__lists_the_requested_xp_and_the_course_together(self):
        """On a quest the student says the XP of, both answers sit in one list, the XP above the course."""
        self.let_students_enter_xp()

        self.hand_in(self.pottery, xp_requested=12)

        self.assertIn(
            '<ul class="comment-details"><li><b>XP requested: 12</b></li><li><b>XP counts toward: Pottery</b></li></ul>',
            self.newest_comment_text(),
        )

    def test_complete__a_quest_handed_in_again_lists_its_new_course(self):
        """A quest returned and handed in again for another course says so under the new comment,
        and the first comment still says what the first hand-in chose."""
        self.hand_in(self.welding)
        # as the teacher's return does, from the row as the hand-in left it: this instance
        # still holds the draft the hand-in published, and saving it would put that back
        self.submission.refresh_from_db()
        self.submission.mark_returned()
        # opening the returned quest is what gives the student a fresh draft to hand in
        self.client.get(reverse('quests:submission', args=[self.submission.id]))

        self.hand_in(self.pottery)

        first, second = [comment.text for comment in Comment.objects.all_with_target_object(self.submission).order_by('id')]
        self.assertIn('XP counts toward: Welding', first)
        self.assertIn('XP counts toward: Pottery', second)
        self.assertNotIn('Welding', second)

    def test_complete__escapes_the_course_name(self):
        """A course name is text, so characters that mean something in HTML are written as text."""
        self.pottery.title = 'Pots & <Pans>'
        self.pottery.save()

        self.hand_in(self.pottery)

        text = self.newest_comment_text()
        self.assertIn('XP counts toward: Pots &amp; &lt;Pans&gt;', text)
        self.assertNotIn('<Pans>', text)

    def test_complete__says_nothing_of_courses_for_a_student_in_one_course(self):
        """A student in a single course is never asked, so there is no choice to write down."""
        only_pottery = baker.make(User)
        baker.make('courses.CourseStudent', user=only_pottery, course=self.pottery,
                   block=baker.make('courses.Block'), semester=self.semester)
        self.submission = baker.make(QuestSubmission, user=only_pottery, quest=baker.make(Quest, xp=5),
                                     semester=self.semester, draft_comment=baker.make(Comment, text='draft'))
        self.client.force_login(only_pottery)

        self.hand_in(None)

        text = self.newest_comment_text()
        self.assertNotIn('XP counts toward', text)
        self.assertNotIn('XP split evenly', text)

    def test_complete__a_comment_on_work_already_handed_in_lists_no_choices(self):
        """Commenting on a quest already handed in changes neither the XP it asks for nor the
        course, so the comment does not claim either."""
        self.let_students_enter_xp()
        self.hand_in(self.welding, xp_requested=12)

        self.hand_in(self.pottery, button='comment', xp_requested=20)

        text = self.newest_comment_text()
        self.assertNotIn('XP requested', text)
        self.assertNotIn('XP counts toward', text)
        self.submission.refresh_from_db()
        self.assertEqual((self.submission.xp_requested, self.submission.registration), (12, self.registrations[self.welding]))

    def test_submission__shows_the_choice_with_the_comment_not_above_it(self):
        """On the submission page, the student and the teacher approving the work both read the
        choice under the comment it was made with, and nowhere else."""
        self.hand_in(self.welding)

        for user in (self.student, self.teacher):
            self.client.force_login(user)
            response = self.client.get(reverse('quests:submission', args=[self.submission.id]))
            self.assertContains(response, 'XP counts toward: Welding', count=1)
            self.assertNotContains(response, 'submission-xp-course')

    def test_ajax_approval_info__shows_the_choice_with_the_comment(self):
        """The row a teacher opens on the approvals page shows the comment, and so the choice with it."""
        self.hand_in(self.welding)
        self.client.force_login(self.teacher)

        response = self.client.post(
            reverse('quests:ajax_approval_info', args=[self.submission.id]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertContains(response, 'XP counts toward: Welding', count=1)
        self.assertNotContains(response, 'submission-xp-course')

    def test_ajax_submission_info__shows_the_choice_with_the_comment(self):
        """The row the student opens in their Completed tab shows the comment, and so the choice with it."""
        self.hand_in(self.welding)

        response = self.client.post(
            reverse('quests:ajax_info_completed', args=[self.submission.id]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertContains(response, 'XP counts toward: Welding', count=1)
        self.assertNotContains(response, 'submission-xp-course')
