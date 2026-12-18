import os
import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.test import override_settings
from django.urls import reverse

from model_bakery import baker

from hackerspace_online.tests.utils import ByteDeckTenantTestCase
from quest_manager.models import Quest, QuestSubmission
from questions.models import Question, QuestionSubmission

User = get_user_model()


# A <form> that opted into warn-unsaved-changes.js. Matching the tag rather than the bare
# attribute name matters: base.html mentions `data-warn-unsaved` in the comment above the
# script tag, so a plain substring is present on every page in the site (#2572).
GUARDED_FORM = r"<form[^>]*\sdata-warn-unsaved"


class QuestionCRUDViewTest(ByteDeckTenantTestCase):
    """Tests for the staff-only question CRUD views (list/create/update/delete)."""

    @classmethod
    def setUpTestData(cls):
        """A teacher, a student, and a quest with short- and long-answer questions
        (the file-upload question is created per-test in setUp, since its uploaded
        file is consumed when read)."""
        cls.test_teacher = User.objects.create_user("test_teacher", password="password", is_staff=True)
        cls.test_student = User.objects.create_user("test_student", password="password")

        cls.quest = baker.make(Quest, xp=5)
        cls.other_quest = baker.make(Quest)
        cls.question1 = baker.make(
            Question, quest=cls.quest, ordinal=1, instructions="Test instructions 1",
        )
        cls.question2 = baker.make(
            Question, quest=cls.quest, ordinal=2, instructions="Test instructions 2",
        )
        cls.long_question1 = baker.make(
            Question, quest=cls.quest, ordinal=4, type="long_answer",
            instructions="Test instructions", solution_text="Test solution text",
        )

    def setUp(self):
        """Set up per-test form data and a file_upload question
        (per-test because its uploaded file is consumed when read)."""
        self.question_form_data = {
            "type": "short_answer",
            "instructions": "Test instructions",
            "solution_text": "Test solution text",
            "required": True,
        }
        self.file_upload = SimpleUploadedFile("file.mp4", b"file_content", content_type="video/mp4")
        self.file_question1 = baker.make(
            Question, quest=self.quest, ordinal=5, type="file_upload",
            instructions="Test instructions", solution_file=self.file_upload,
        )
        self.question_form_file_data = {
            "type": "file_upload",
            "instructions": "Test instructions",
            "required": True,
            "solution_file": SimpleUploadedFile("file2.mp4", b"file_content", content_type="video/mp4"),
            "allowed_file_type": "video",
        }

    def assertNoFormErrors(self, response):
        """Fail with the form's errors if the response re-rendered the form instead of redirecting."""
        if response.context and "form" in response.context:
            self.fail(f"Form errors: {response.context['form'].errors}")
        self.assertEqual(response.status_code, 302)

    def test_all_question_page_status_codes__anonymous(self):
        """If not logged in then all question views should redirect to the login page."""
        self.assertRedirectsLogin("questions:list", kwargs={"quest_id": self.quest.id})
        self.assertRedirectsLogin(
            "questions:create", kwargs={"quest_id": self.quest.id, "question_type": "short_answer"})
        self.assertRedirectsLogin(
            "questions:update", kwargs={"quest_id": self.quest.id, "pk": self.question1.id})
        self.assertRedirectsLogin(
            "questions:delete", kwargs={"quest_id": self.quest.id, "pk": self.question1.id})

    def test_all_question_page_status_codes__student(self):
        """Students get a 403 from every question view: question CRUD is staff-only."""
        self.client.force_login(self.test_student)
        self.assert403("questions:list", kwargs={"quest_id": self.quest.id})
        self.assert403(
            "questions:create", kwargs={"quest_id": self.quest.id, "question_type": "short_answer"})
        self.assert403(
            "questions:update", kwargs={"quest_id": self.quest.id, "pk": self.question1.id})
        self.assert403(
            "questions:delete", kwargs={"quest_id": self.quest.id, "pk": self.question1.id})

    def test_list__teacher_sees_questions(self):
        """Teachers can view a quest's question list, which displays each question's
        (truncated) instructions."""
        self.client.force_login(self.test_teacher)
        response = self.assert200("questions:list", kwargs={"quest_id": self.quest.id})
        self.assertTemplateUsed(response, "questions/question_list.html")
        # NOTE: instructions are truncated at 20 characters in the table, so these
        # fixture instructions must be shorter than that to assert on them
        self.assertContains(response, self.question1.instructions)
        self.assertContains(response, self.question2.instructions)

    def test_list__help_text_uses_no_em_dashes(self):
        """The page's copy keeps to the project's punctuation (#2357).

        Em dashes are ruled out in anything users read, so the help text explaining what
        questions do uses a colon and a comma where it needs a break in a sentence.
        """
        self.client.force_login(self.test_teacher)

        response = self.assert200("questions:list", kwargs={"quest_id": self.quest.id})

        # each of these names the character it is asserting is absent, hence the markers
        self.assertNotContains(response, "—")  # em-dash-ok
        self.assertNotContains(response, "&mdash;")  # em-dash-ok

    def test_list__help_text_says_files_save_with_the_draft(self):
        """The page's copy matches how draft saving works (#2551).

        Files save with the student's draft (#1459), so the sentence explaining answers to
        teachers must not claim a file waits for the submit: a teacher reading that would
        tell students their files are not safe until they submit.
        """
        self.client.force_login(self.test_teacher)

        response = self.assert200("questions:list", kwargs={"quest_id": self.quest.id})

        self.assertContains(response, "chosen files included")
        self.assertNotContains(response, "upload when the quest is submitted")

    def test_list__help_text_says_how_often_a_draft_saves(self):
        """The page's copy matches how often a draft actually saves (#2571).

        A draft is written by a 60-second timer and by the Save Draft button, and by nothing
        else: there is no keystroke, change or unload handler. So the sentence names the
        interval and the button, and must not say answers save "as they type", which the third
        assertion guards: a teacher reading that tells students their typing is safe when up to
        a minute of it is not.
        """
        self.client.force_login(self.test_teacher)

        response = self.assert200("questions:list", kwargs={"quest_id": self.quest.id})

        self.assertContains(response, "autosaves about every minute")
        self.assertContains(response, "Save Draft")
        self.assertNotContains(response, "as they type")

    def test_list__an_image_solution_shows_as_a_thumbnail(self):
        """A picture used as a solution is shown in the table, not just named (#2172).

        The Solution column is narrow, so the thumbnail stands in for the download link
        rather than sitting beside it.
        """
        image_question = baker.make(
            Question, quest=self.quest, ordinal=7, type="file_upload",
            instructions="Upload a photo", solution_file=SimpleUploadedFile("example.png", b"pretend image"),
        )
        self.client.force_login(self.test_teacher)

        response = self.assert200("questions:list", kwargs={"quest_id": self.quest.id})

        self.assertContains(response, '<img class="question-media-thumb"')
        self.assertContains(response, image_question.solution_file.url)

    def test_list__a_video_solution_stays_a_link(self):
        """A video solution is named rather than embedded: a player has no room in the column."""
        self.client.force_login(self.test_teacher)

        response = self.assert200("questions:list", kwargs={"quest_id": self.quest.id})

        # the setUp file question's solution is an .mp4
        self.assertNotContains(response, "<video")
        self.assertContains(response, self.file_question1.solution_file.url)

    def test_list__invalid_quest_404(self):
        """The question list for a nonexistent quest is a 404."""
        self.client.force_login(self.test_teacher)
        self.assert404("questions:list", kwargs={"quest_id": 99999999})

    def test_create__teacher_get(self):
        """Teachers can open the create form for a supported question type."""
        self.client.force_login(self.test_teacher)
        self.assert200(
            "questions:create", kwargs={"quest_id": self.quest.id, "question_type": "short_answer"})

    def test_create__form_warns_about_unsaved_changes(self):
        """Creating or editing a question opts into the unsaved-changes guard (#2572).

        A teacher part way through writing a question's instructions, solution and marker
        notes loses all of it to a stray click on the navbar, with nothing saved anywhere
        until they submit. `data-warn-unsaved` is the attribute warn-unsaved-changes.js binds.

        Matched inside a form tag, not anywhere on the page: base.html names the attribute in
        the HTML comment above the script, so a plain substring assertion passes on every page
        in the site whether or not any form opted in.
        """
        self.client.force_login(self.test_teacher)

        created = self.assert200(
            "questions:create", kwargs={"quest_id": self.quest.id, "question_type": "short_answer"})
        updated = self.assert200(
            "questions:update", kwargs={"quest_id": self.quest.id, "pk": self.question1.id})

        self.assertRegex(created.content.decode(), GUARDED_FORM)
        self.assertRegex(updated.content.decode(), GUARDED_FORM)

    def test_create__invalid_type_404(self):
        """Creating a question with an unsupported type in the URL is a 404 (not a crash)."""
        self.client.force_login(self.test_teacher)
        self.assert404(
            "questions:create",
            kwargs={"quest_id": self.quest.id, "question_type": "invalid_question_type"})

    def test_create__student_denied_nothing_created(self):
        """A student POSTing to the create view gets a 403 and no question is created."""
        self.client.force_login(self.test_student)
        question_count_before = Question.objects.count()
        response = self.client.post(
            reverse("questions:create",
                    kwargs={"quest_id": self.quest.id, "question_type": "short_answer"}),
            data=self.question_form_data,
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Question.objects.count(), question_count_before)

    def test_create__teacher_short_answer(self):
        """A teacher can create a short answer question; it lands on the quest at the next
        ordinal and redirects back to the question list."""
        self.client.force_login(self.test_teacher)
        question_count_before = Question.objects.count()
        response = self.client.post(
            reverse("questions:create",
                    kwargs={"quest_id": self.quest.id, "question_type": "short_answer"}),
            data=self.question_form_data,
        )
        self.assertNoFormErrors(response)
        self.assertRedirects(response, reverse("questions:list", kwargs={"quest_id": self.quest.id}))
        self.assertEqual(Question.objects.count(), question_count_before + 1)
        new_question = Question.objects.filter(quest=self.quest).order_by("ordinal").last()
        self.assertEqual(new_question.instructions, "Test instructions")
        self.assertEqual(new_question.ordinal, 6)  # next_ordinal: after the setUp file question's ordinal 5

    def test_create__teacher_file_upload(self):
        """A teacher can create a file upload question, including its solution file."""
        self.client.force_login(self.test_teacher)
        question_count_before = Question.objects.count()
        response = self.client.post(
            reverse("questions:create",
                    kwargs={"quest_id": self.quest.id, "question_type": "file_upload"}),
            data=self.question_form_file_data,
        )
        self.assertNoFormErrors(response)
        self.assertEqual(Question.objects.count(), question_count_before + 1)
        new_question = Question.objects.filter(quest=self.quest, type="file_upload").order_by("ordinal").last()
        self.assertEqual(new_question.allowed_file_type, "video")
        self.assertEqual(new_question.solution_file.read(), b"file_content")

    def test_update__teacher_get_short_answer(self):
        """The update form shows the question's existing content."""
        self.client.force_login(self.test_teacher)
        response = self.client.get(
            reverse("questions:update",
                    kwargs={"quest_id": self.quest.id, "pk": self.question2.id}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.question2.instructions)

    def test_update__teacher_get_long_answer(self):
        """The update form for a long answer question shows its instructions and solution text."""
        self.client.force_login(self.test_teacher)
        response = self.client.get(
            reverse("questions:update",
                    kwargs={"quest_id": self.quest.id, "pk": self.long_question1.id}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.long_question1.instructions)
        self.assertContains(response, self.long_question1.solution_text)

    def test_update__teacher_get_file_upload(self):
        """The update form for a file upload question shows its instructions and keeps the
        existing solution file."""
        self.client.force_login(self.test_teacher)
        response = self.client.get(
            reverse("questions:update",
                    kwargs={"quest_id": self.quest.id, "pk": self.file_question1.id}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.file_question1.instructions)
        self.assertEqual(response.context["question"].solution_file.read(), b"file_content")

    def test_update__teacher_post(self):
        """A teacher can update a question; the changes persist."""
        self.client.force_login(self.test_teacher)
        self.question_form_data["instructions"] = "Updated instructions"
        response = self.client.post(
            reverse("questions:update",
                    kwargs={"quest_id": self.quest.id, "pk": self.question1.id}),
            data=self.question_form_data,
        )
        self.assertNoFormErrors(response)
        self.question1.refresh_from_db()
        self.assertEqual(self.question1.instructions, "Updated instructions")

    def test_update__wrong_quest_404(self):
        """A question can't be addressed through another quest's URL: the update view 404s
        when the quest_id doesn't match the question's quest."""
        self.client.force_login(self.test_teacher)
        self.assert404(
            "questions:update",
            kwargs={"quest_id": self.other_quest.id, "pk": self.question1.id})

    def test_delete__teacher_get_confirmation(self):
        """The delete view shows a confirmation page."""
        self.client.force_login(self.test_teacher)
        self.assert200(
            "questions:delete", kwargs={"quest_id": self.quest.id, "pk": self.question1.id})

    def test_delete__teacher_post(self):
        """A teacher can delete a question; only that question is removed, and the view
        redirects back to the question list."""
        self.client.force_login(self.test_teacher)
        previous_question_count = Question.objects.count()
        response = self.client.post(
            reverse("questions:delete",
                    kwargs={"quest_id": self.quest.id, "pk": self.question1.id}))
        self.assertRedirects(response, reverse("questions:list", kwargs={"quest_id": self.quest.id}))
        self.assertFalse(Question.objects.filter(id=self.question1.id).exists())
        self.assertTrue(Question.objects.filter(id=self.question2.id).exists())
        self.assertEqual(Question.objects.count(), previous_question_count - 1)

    def test_delete__wrong_quest_404(self):
        """A question can't be deleted through another quest's URL."""
        self.client.force_login(self.test_teacher)
        self.assert404(
            "questions:delete",
            kwargs={"quest_id": self.other_quest.id, "pk": self.question1.id})
        self.assertTrue(Question.objects.filter(id=self.question1.id).exists())


class QuestionNextUrlTest(ByteDeckTenantTestCase):
    """The question pages return to a `next` URL when given one (#2971).

    The quest form's Submission Questions section links to them with `next` set to the form,
    so a teacher adding or editing a question from there lands back in the quest. Without
    `next`, or with one pointing off the site, they return to the quest's question list.
    """

    @classmethod
    def setUpTestData(cls):
        """A teacher and a quest with one question."""
        cls.test_teacher = User.objects.create_user("test_teacher", password="password", is_staff=True)
        cls.quest = baker.make(Quest)
        cls.question = baker.make(Question, quest=cls.quest, ordinal=1, instructions="Q1")
        cls.form_url = reverse("quests:quest_update", args=[cls.quest.id]) + "#submission-questions"
        cls.list_url = reverse("questions:list", kwargs={"quest_id": cls.quest.id})

    def setUp(self):
        """Log the teacher in and set up valid question form data."""
        self.client.force_login(self.test_teacher)
        self.question_form_data = {
            "type": "short_answer",
            "instructions": "Test instructions",
            "required": True,
        }

    def _create_url(self):
        """The create page for a short-answer question on the quest."""
        return reverse("questions:create", kwargs={"quest_id": self.quest.id, "question_type": "short_answer"})

    def _update_url(self):
        """The edit page for the quest's question."""
        return reverse("questions:update", kwargs={"quest_id": self.quest.id, "pk": self.question.id})

    def _delete_url(self):
        """The delete confirmation page for the quest's question."""
        return reverse("questions:delete", kwargs={"quest_id": self.quest.id, "pk": self.question.id})

    def test_create__returns_to_next(self):
        """A question created from the quest form goes back to the form."""
        response = self.client.post(self._create_url(), data={**self.question_form_data, "next": self.form_url})

        self.assertRedirects(response, self.form_url, fetch_redirect_response=False)
        self.assertTrue(Question.objects.filter(quest=self.quest, instructions="Test instructions").exists())

    def test_create__carries_next_through_the_form(self):
        """The page keeps `next` for the post that saves the question, and its Cancel goes there."""
        response = self.client.get(self._create_url(), data={"next": self.form_url})

        self.assertContains(response, f'<input type="hidden" name="next" value="{self.form_url}">', html=True)
        self.assertContains(response, f'href="{self.form_url}" role="button" class="btn btn-danger">Cancel</a>')

    def test_create__without_next_returns_to_the_list(self):
        """With no `next`, the question list is still where a new question leads, and its Cancel goes there."""
        response = self.client.get(self._create_url())
        self.assertNotContains(response, 'name="next"')
        self.assertContains(response, f'href="{self.list_url}" role="button" class="btn btn-danger">Cancel</a>')

        response = self.client.post(self._create_url(), data=self.question_form_data)
        self.assertRedirects(response, self.list_url)

    def test_create__ignores_next_off_the_site(self):
        """A `next` pointing at another site is ignored, so the page can't be used to send a teacher there."""
        response = self.client.post(
            self._create_url(), data={**self.question_form_data, "next": "https://example.com/"})

        self.assertRedirects(response, self.list_url)

    def test_update__returns_to_next(self):
        """A question edited from the quest form goes back to the form."""
        response = self.client.post(self._update_url(), data={**self.question_form_data, "next": self.form_url})

        self.assertRedirects(response, self.form_url, fetch_redirect_response=False)

    def test_update__ignores_next_off_the_site(self):
        """An edited question goes back to its list when `next` points off the site."""
        response = self.client.post(
            self._update_url(), data={**self.question_form_data, "next": "//example.com/"})

        self.assertRedirects(response, self.list_url)

    def test_delete__returns_to_next(self):
        """A question deleted from the quest form goes back to the form."""
        response = self.client.post(self._delete_url(), data={"next": self.form_url})

        self.assertRedirects(response, self.form_url, fetch_redirect_response=False)
        self.assertFalse(Question.objects.filter(pk=self.question.pk).exists())

    def test_delete__confirmation_carries_next(self):
        """The confirmation keeps `next` for its post, and its Cancel goes there."""
        response = self.client.get(self._delete_url(), data={"next": self.form_url})

        self.assertContains(response, f'<input type="hidden" name="next" value="{self.form_url}">', html=True)
        self.assertContains(response, f'href="{self.form_url}" role="button" class="btn btn-info">Cancel</a>')

    def test_delete__without_next_returns_to_the_list(self):
        """With no `next`, deleting a question returns to the question list, and its Cancel goes there."""
        response = self.client.get(self._delete_url())
        self.assertContains(response, f'href="{self.list_url}" role="button" class="btn btn-info">Cancel</a>')

        response = self.client.post(self._delete_url())
        self.assertRedirects(response, self.list_url)


class QuestionTableMoveArrowsTest(ByteDeckTenantTestCase):
    """The move arrows render only where the page can act on them (#2568).

    The snippet's arrows post to `questions:move`, whose non-AJAX path redirects to the
    question list. Only the question list binds the handler that posts them in the background
    instead, so anywhere else a click would silently relocate the reader: off a quest they were
    reading, off a submission they were marking, or out of a Library export they were partway
    through.
    """

    @classmethod
    def setUpTestData(cls):
        """A teacher and a quest with two questions, so the table has rows to act on."""
        cls.test_teacher = User.objects.create_user("test_teacher", password="password", is_staff=True)
        cls.quest = baker.make(Quest, name="Reorderable Quest")
        cls.q1 = baker.make(Question, quest=cls.quest, ordinal=1, instructions="First question")
        cls.q2 = baker.make(Question, quest=cls.quest, ordinal=2, instructions="Second question")

    def _render_snippet(self, **extra):
        """Render the question table snippet on its own, outside any page that includes it.

        Args:
            **extra: context merged over the quest and its questions, so a test can render
                the snippet the way a given caller would (`can_reorder_questions=True` for
                one that binds the move handler).

        Returns:
            str: the rendered table HTML.
        """
        return render_to_string(
            "questions/snippets/question_table.html",
            {"quest": self.quest, "questions": Question.objects.filter(quest=self.quest), **extra},
        )

    def test_question_table__withholds_the_move_arrows_by_default(self):
        """A template that includes this snippet gets no arrows unless it asks for them.

        The default is off so a page cannot inherit buttons whose handler it does not have,
        which is how they came to be on three pages that strand the reader.
        """
        table = self._render_snippet()

        self.assertNotIn("question-move-form", table)

    def test_question_table__keeps_edit_and_delete_without_the_arrows(self):
        """Only the arrows are withheld: Edit and Delete are plain links to other pages.

        Leaving the page is what a link promises, so those stay wherever the table renders
        with actions at all.
        """
        table = self._render_snippet()

        self.assertIn('title="Edit"', table)
        self.assertIn('title="Delete"', table)

    def test_question_table__renders_the_move_arrows_when_asked(self):
        """A caller that binds the handler gets the arrows by passing the flag."""
        table = self._render_snippet(can_reorder_questions=True)

        self.assertIn("question-move-form", table)
        self.assertIn('title="Move up"', table)
        self.assertIn('title="Move down"', table)

    def test_question_table__in_quest_form_arrows_are_buttons(self):
        """Inside the quest's own form the arrows are buttons carrying their move URL, not forms (#2971).

        A <form> can't nest in another, so the browser would drop the arrow's own form and the
        click would submit the quest form instead.
        """
        table = self._render_snippet(can_reorder_questions=True, in_quest_form=True)

        self.assertNotIn("<form", table)
        move_down = reverse("questions:move", kwargs={"quest_id": self.quest.id, "pk": self.q1.id, "direction": "down"})
        self.assertIn(f'data-move-url="{move_down}"', table)
        self.assertIn('type="button"', table)

    def test_question_table__in_quest_form_links_return_to_the_form(self):
        """In the quest form, Edit and Delete carry `next` back to the form's Submission Questions (#2971)."""
        table = self._render_snippet(in_quest_form=True)

        back_here = f"?next={reverse('quests:quest_update', args=[self.quest.id])}%23submission-questions"
        self.assertIn(self.q1.get_absolute_url() + back_here, table)
        self.assertIn(reverse("questions:delete", args=[self.quest.id, self.q1.id]) + back_here, table)

    def test_question_table__links_carry_no_next_elsewhere(self):
        """Everywhere else, Edit and Delete are the plain links they were, leading back to the question list."""
        table = self._render_snippet(can_reorder_questions=True)

        self.assertNotIn("?next=", table)

    def test_QuestionList__renders_the_move_arrows(self):
        """The question list is the page built to reorder from, so it shows them."""
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse("questions:list", kwargs={"quest_id": self.quest.id}))

        self.assertContains(response, "question-move-form")

    def test_quest_detail__shows_the_questions_without_the_move_arrows(self):
        """A teacher reading a quest sees its questions but cannot reorder from there.

        Asserting the panel is present matters as much as the arrows being absent: without it
        this passes for the wrong reason on any page that renders no question table at all.
        The panel's own Manage Questions button is the way to the page that can reorder.
        """
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse("quests:quest_detail", args=[self.quest.id]))

        self.assertContains(response, "Submission Questions")
        self.assertContains(response, "First question")
        self.assertContains(response, "Manage Questions")
        self.assertNotContains(response, "question-move-form")


class QuestionTableViewTest(ByteDeckTenantTestCase):
    """Tests for QuestionTableView: the quest's question table as saved, for the reorder script to
    redraw from after a move whose answer was lost (#2971)."""

    @classmethod
    def setUpTestData(cls):
        """A teacher, a student, and a quest with three questions saved in the order Q2, Q1, Q3."""
        cls.test_teacher = User.objects.create_user("test_teacher", password="password", is_staff=True)
        cls.test_student = User.objects.create_user("test_student", password="password")

        cls.quest = baker.make(Quest)
        cls.q1 = baker.make(Question, quest=cls.quest, ordinal=2, instructions="Q1")
        cls.q2 = baker.make(Question, quest=cls.quest, ordinal=1, instructions="Q2")
        cls.q3 = baker.make(Question, quest=cls.quest, ordinal=3, instructions="Q3")

    def _table(self, quest_id=None, **params):
        """GET the table of the quest with quest_id (by default this one) with query params.

        Returns:
            HttpResponse: the response.
        """
        return self.client.get(reverse("questions:table", kwargs={"quest_id": quest_id or self.quest.id}), params)

    def test_table__anonymous_redirected_to_login(self):
        """Anonymous users are redirected to login."""
        self.assertRedirectsLogin("questions:table", kwargs={"quest_id": self.quest.id})

    def test_table__student_denied(self):
        """A student gets a 403: the table shows the questions' solutions, and is staff-only."""
        self.client.force_login(self.test_student)

        self.assertEqual(self._table().status_code, 403)

    def test_table__the_list_table_in_the_saved_order(self):
        """The table comes back as JSON under `question_table_html`, in the saved order, with the
        question list's move forms."""
        self.client.force_login(self.test_teacher)

        html = self._table().json()["question_table_html"]

        self.assertLess(html.index("Q2"), html.index("Q1"))
        self.assertLess(html.index("Q1"), html.index("Q3"))
        self.assertIn("question-move-form", html)
        self.assertNotIn("data-move-url", html)

    def test_table__the_quest_form_table_when_asked(self):
        """With `in_quest_form=1` the table is drawn as the quest form's Submission Questions
        section draws it: move buttons rather than forms, and links that return to the form."""
        self.client.force_login(self.test_teacher)

        html = self._table(in_quest_form="1").json()["question_table_html"]

        self.assertIn("data-move-url", html)
        self.assertNotIn("question-move-form", html)
        self.assertIn("%23submission-questions", html)

    def test_table__archived_quest(self):
        """An archived quest's table still comes back: a quest archived while its form is open
        mustn't leave the reorder script without a table to redraw from."""
        self.client.force_login(self.test_teacher)
        Quest.objects.filter(pk=self.quest.pk).update(archived=True)

        response = self._table()

        self.assertEqual(response.status_code, 200)
        self.assertIn("Q1", response.json()["question_table_html"])

    def test_table__unknown_quest_404(self):
        """A quest that doesn't exist is a 404."""
        self.client.force_login(self.test_teacher)

        self.assertEqual(self._table(quest_id=self.quest.id + 1000).status_code, 404)

    def test_table__read_only(self):
        """Only GET is allowed: the view reads the table and changes nothing."""
        self.client.force_login(self.test_teacher)

        response = self.client.post(reverse("questions:table", kwargs={"quest_id": self.quest.id}))

        self.assertEqual(response.status_code, 405)

    def test_question_list__names_the_table_url_for_the_script(self):
        """The question list's table carries the URL the reorder script redraws it from."""
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse("questions:list", kwargs={"quest_id": self.quest.id}))

        self.assertContains(response, f'data-table-url="{reverse("questions:table", kwargs={"quest_id": self.quest.id})}"')


class QuestionMoveViewTest(ByteDeckTenantTestCase):
    """Tests for QuestionMoveView: staff-only up/down reordering of a quest's questions."""

    @classmethod
    def setUpTestData(cls):
        """A teacher, a student, and a quest with three questions at ordinals 1, 2, 3
        (and a second quest to test cross-quest URL rejection)."""
        cls.test_teacher = User.objects.create_user("test_teacher", password="password", is_staff=True)
        cls.test_student = User.objects.create_user("test_student", password="password")

        cls.quest = baker.make(Quest)
        cls.other_quest = baker.make(Quest)
        cls.q1 = baker.make(Question, quest=cls.quest, ordinal=1, instructions="Q1")
        cls.q2 = baker.make(Question, quest=cls.quest, ordinal=2, instructions="Q2")
        cls.q3 = baker.make(Question, quest=cls.quest, ordinal=3, instructions="Q3")

    def _move(self, question, direction, quest=None):
        """POST to move `question` in `direction`, scoped to `quest` (defaults to its own quest)."""
        quest = quest or self.quest
        return self.client.post(reverse(
            "questions:move", kwargs={"quest_id": quest.id, "pk": question.id, "direction": direction}))

    def _ordinals(self):
        """Return {instructions: ordinal} for the quest's questions, read fresh from the DB."""
        return {q.instructions: q.ordinal for q in Question.objects.filter(quest=self.quest)}

    def test_move__anonymous_redirected_to_login(self):
        """Anonymous users are redirected to login and can't reorder questions."""
        self.assertRedirectsLogin(
            "questions:move", kwargs={"quest_id": self.quest.id, "pk": self.q2.id, "direction": "up"})

    def test_move__student_denied(self):
        """A student gets a 403 and the ordering is unchanged: reordering is staff-only."""
        self.client.force_login(self.test_student)
        response = self._move(self.q2, "up")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._ordinals(), {"Q1": 1, "Q2": 2, "Q3": 3})

    def test_move__down_swaps_with_next(self):
        """Moving a question down swaps its ordinal with the next question's, and redirects
        back to the question list."""
        self.client.force_login(self.test_teacher)
        response = self._move(self.q1, "down")
        self.assertRedirects(response, reverse("questions:list", kwargs={"quest_id": self.quest.id}))
        self.assertEqual(self._ordinals(), {"Q1": 2, "Q2": 1, "Q3": 3})

    def test_move__up_swaps_with_previous(self):
        """Moving a question up swaps its ordinal with the previous question's."""
        self.client.force_login(self.test_teacher)
        self._move(self.q3, "up")
        self.assertEqual(self._ordinals(), {"Q1": 1, "Q2": 3, "Q3": 2})

    def test_move__up_at_top_is_noop(self):
        """Moving the first question up does nothing (there is no neighbour above it)."""
        self.client.force_login(self.test_teacher)
        response = self._move(self.q1, "up")
        self.assertRedirects(response, reverse("questions:list", kwargs={"quest_id": self.quest.id}))
        self.assertEqual(self._ordinals(), {"Q1": 1, "Q2": 2, "Q3": 3})

    def test_move__down_at_bottom_is_noop(self):
        """Moving the last question down does nothing (there is no neighbour below it)."""
        self.client.force_login(self.test_teacher)
        self._move(self.q3, "down")
        self.assertEqual(self._ordinals(), {"Q1": 1, "Q2": 2, "Q3": 3})

    def test_move__follows_display_order_across_ordinal_gaps(self):
        """Reordering follows display order, not ordinal arithmetic: a question moves past its
        nearest neighbour even when ordinals are non-contiguous (e.g. after deletions)."""
        self.client.force_login(self.test_teacher)
        # open gaps so ordinals are 1, 5, 9 (as could happen after deleting questions)
        Question.objects.filter(pk=self.q2.pk).update(ordinal=5)
        Question.objects.filter(pk=self.q3.pk).update(ordinal=9)
        # moving Q3 (last, ordinal 9) up swaps it with its nearest neighbour Q2 (ordinal 5)
        self._move(self.q3, "up")
        self.assertEqual(self._ordinals(), {"Q1": 1, "Q2": 9, "Q3": 5})
        # the resulting display order is Q1, Q3, Q2
        ordered = list(Question.objects.filter(quest=self.quest).values_list("instructions", flat=True))
        self.assertEqual(ordered, ["Q1", "Q3", "Q2"])

    def test_move__invalid_direction_404(self):
        """A direction other than up/down in the URL is a 404, and nothing is reordered."""
        self.client.force_login(self.test_teacher)
        response = self.client.post(reverse(
            "questions:move", kwargs={"quest_id": self.quest.id, "pk": self.q1.id, "direction": "sideways"}))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._ordinals(), {"Q1": 1, "Q2": 2, "Q3": 3})

    def test_move__wrong_quest_404(self):
        """A question can't be moved through another quest's URL; the ordering is unchanged."""
        self.client.force_login(self.test_teacher)
        response = self._move(self.q1, "down", quest=self.other_quest)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._ordinals(), {"Q1": 1, "Q2": 2, "Q3": 3})

    def test_move__get_not_allowed(self):
        """The move endpoint is POST-only; a GET returns 405 Method Not Allowed."""
        self.client.force_login(self.test_teacher)
        response = self.client.get(reverse(
            "questions:move", kwargs={"quest_id": self.quest.id, "pk": self.q1.id, "direction": "up"}))
        self.assertEqual(response.status_code, 405)

    def _move_by_ajax(self, question, direction):
        """POST a move the way the question list's JavaScript does.

        Args:
            question (Question): the question to move.
            direction (str): 'up' or 'down'.

        Returns:
            HttpResponse: the view's response to an XHR.
        """
        return self.client.post(
            reverse("questions:move", kwargs={"quest_id": self.quest.id, "pk": question.id, "direction": direction}),
            headers={"x-requested-with": "XMLHttpRequest"},
        )

    def test_move__ajax_returns_the_table_in_the_new_order(self):
        """A background move answers with the re-rendered table, in the order it just set (#2216).

        The page swaps that HTML into the list, which is what keeps the teacher's place on a
        long list of questions.
        """
        self.client.force_login(self.test_teacher)

        response = self._move_by_ajax(self.q1, "down")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._ordinals(), {"Q1": 2, "Q2": 1, "Q3": 3})
        table = response.json()["question_table_html"]
        self.assertLess(table.index("Q2"), table.index("Q1"), "the table came back in the old order")

    def test_move__ajax_table_still_carries_the_move_arrows(self):
        """The table a move hands back can itself be moved from, so a reorder can continue.

        This HTML replaces the one the teacher just clicked in, and reordering takes several
        clicks. The snippet withholds the arrows unless the caller asks for them (#2568), so
        the view has to ask: without that a move would work once and return a table with
        nothing left to click.
        """
        self.client.force_login(self.test_teacher)

        response = self._move_by_ajax(self.q1, "down")

        table = response.json()["question_table_html"]
        self.assertIn("question-move-form", table)
        self.assertIn("Move up", table)
        self.assertIn("Move down", table)

    def test_move__ajax_table_disables_the_arrows_at_the_ends_of_the_list(self):
        """The re-rendered table decides which arrows are dead, so the page never has to.

        A question moved to the top can go no further, and the returned HTML says so: it is
        the same template the page was built from, rendered by the same server.
        """
        self.client.force_login(self.test_teacher)

        table = self._move_by_ajax(self.q2, "up").json()["question_table_html"]

        up_at_top = reverse(
            "questions:move", kwargs={"quest_id": self.quest.id, "pk": self.q2.id, "direction": "up"})
        # the form of the question now at the top, up to its button's disabled attribute
        form_start = table.index(up_at_top)
        self.assertIn("disabled", table[form_start:table.index("</form>", form_start)])

    def test_move__ajax_at_the_end_of_the_list_still_returns_the_table(self):
        """A move with nowhere to go answers with the list as it stands.

        The arrows at the ends are disabled, so this happens when a stale page is clicked
        after someone else reordered the quest: the reply shows that person's order.
        """
        self.client.force_login(self.test_teacher)

        response = self._move_by_ajax(self.q1, "up")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._ordinals(), {"Q1": 1, "Q2": 2, "Q3": 3})
        self.assertIn("Q1", response.json()["question_table_html"])

    def test_move__ajax_from_the_quest_form_returns_its_table(self):
        """A move posted from the quest form gets back the table as the form shows it (#2971).

        The table replaces the one inside the quest's form, so its arrows must again be
        buttons rather than nested forms, and its links must again lead back to the form.
        """
        self.client.force_login(self.test_teacher)

        response = self.client.post(
            reverse("questions:move", kwargs={"quest_id": self.quest.id, "pk": self.q1.id, "direction": "down"}),
            data={"in_quest_form": "1"},
            headers={"x-requested-with": "XMLHttpRequest"},
        )

        self.assertEqual(self._ordinals(), {"Q1": 2, "Q2": 1, "Q3": 3})
        table = response.json()["question_table_html"]
        self.assertNotIn("question-move-form", table)
        self.assertIn("data-move-url", table)
        self.assertIn("%23submission-questions", table)

    def test_move__a_plain_post_redirects_to_the_list(self):
        """A form post that is not an XHR redirects to the question list.

        That is the path a browser running no JavaScript takes, so reordering works there
        too: each click reloads the list in its new order.
        """
        self.client.force_login(self.test_teacher)

        response = self._move(self.q1, "down")

        self.assertRedirects(response, reverse("questions:list", kwargs={"quest_id": self.quest.id}))


class AnswerFileDownloadViewTest(ByteDeckTenantTestCase):
    """A script-capable answer is handed over as a download, and only to people entitled to it (#2559)."""

    @classmethod
    def setUpClass(cls):
        """Redirect MEDIA_ROOT to a temp directory, deleted along with the class.

        These tests store real files. Without this they pile up in the project's
        _media_uploads and Django's storage dedupes the repeated name on the next run, so a
        suite that passes once fails on every rerun in the same workspace.
        """
        cls._temp_media = tempfile.mkdtemp(prefix="test-media-answer-download-")
        cls._media_override = override_settings(MEDIA_ROOT=cls._temp_media)
        cls._media_override.enable()
        # registered before super(), so they run after the base class's own cleanups: LIFO
        cls.addClassCleanup(cls._media_override.disable)
        cls.addClassCleanup(shutil.rmtree, cls._temp_media, ignore_errors=True)
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        """A teacher, a student, and a quest with one question that opted into web files."""
        cls.test_teacher = User.objects.create_user("test_teacher", password="password", is_staff=True)
        cls.test_student = User.objects.create_user("test_student", password="password")
        cls.quest = baker.make(Quest)
        cls.question = baker.make(
            Question, quest=cls.quest, ordinal=1, type="file_upload",
            allowed_file_type="all", allow_script_capable_files=True,
        )

    def answer(self, uploaded_file=None, user=None):
        """A published answer holding a stored file.

        Args:
            uploaded_file: the file to store; a small HTML page by default.
            user (User): whose submission it is; defaults to self.test_student.

        Returns:
            QuestionSubmission: the answer row.
        """
        if uploaded_file is None:
            uploaded_file = SimpleUploadedFile(
                "index.html", b"<h1>my page</h1>", content_type="text/html")
        submission = baker.make(QuestSubmission, quest=self.quest, user=user or self.test_student)
        return baker.make(
            QuestionSubmission, quest_submission=submission, question=self.question,
            response_file=uploaded_file,
        )

    def test_answer_file_download__owner_gets_the_file_as_an_attachment(self):
        """The student's own answer downloads, rather than rendering in the browser.

        The Content-Disposition is the whole point: an HTML answer opened as a page would run
        its script in whoever opened it, which is the stored XSS this feature exists to avoid.
        """
        answer = self.answer()
        self.client.force_login(self.test_student)

        response = self.client.get(reverse("questions:answer_file_download", args=[answer.pk]))

        self.assertEqual(response.status_code, 200)
        disposition = response.headers["Content-Disposition"]
        self.assertIn("attachment", disposition)
        self.assertIn(os.path.basename(answer.response_file.name), disposition)
        self.assertEqual(b"".join(response.streaming_content), b"<h1>my page</h1>")

    def test_answer_file_download__staff_may_download_a_students_answer(self):
        """Markers reach it too: reading the file is how a web design answer gets marked."""
        answer = self.answer()
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse("questions:answer_file_download", args=[answer.pk]))

        self.assertEqual(response.status_code, 200)

    def test_answer_file_download__another_student_is_refused(self):
        """Someone else's answer is not theirs to fetch."""
        answer = self.answer()
        self.client.force_login(User.objects.create_user("nosy", password="password"))

        self.assert404("questions:answer_file_download", args=[answer.pk])

    def test_answer_file_download__an_answer_with_no_file_is_404(self):
        """Nothing to hand over, so the view refuses rather than failing on an empty file."""
        submission = baker.make(QuestSubmission, quest=self.quest, user=self.test_student)
        answer = baker.make(
            QuestionSubmission, quest_submission=submission, question=self.question,
        )
        self.client.force_login(self.test_student)

        self.assert404("questions:answer_file_download", args=[answer.pk])

    def test_answer_file_download__anonymous_redirects_to_login(self):
        """Login-only, like every other view that reaches a student's submitted work."""
        answer = self.answer()

        self.assertRedirectsLogin("questions:answer_file_download", args=[answer.pk])

    def render_answers(self, answer):
        """Render the published-answers table for one answer.

        Args:
            answer (QuestionSubmission): the answer to render.

        Returns:
            str: the rendered HTML.
        """
        return render_to_string("questions/snippets/comment_answers.html", {"answers": [answer]})

    def test_display__a_script_capable_answer_links_the_download_view_not_the_file(self):
        """The answers table never points at a script-capable file's storage URL (#2559).

        Following a link to the stored file opens the student's HTML as a page in the marker's
        session, which is the whole vulnerability. The link goes to the download view instead.
        """
        answer = self.answer()

        html = self.render_answers(answer)

        self.assertIn(reverse("questions:answer_file_download", args=[answer.pk]), html)
        self.assertNotIn(f'href="{answer.response_file.url}"', html)

    def test_display__an_svg_answer_is_shown_as_a_picture(self):
        """An SVG answer renders through an <img>, and still downloads from its link.

        Browsers run no script, external reference or interactivity in SVG-as-image mode, so
        this is safe without sanitising the file, and a graphic design student's artwork can be
        looked at rather than only downloaded.
        """
        answer = self.answer(SimpleUploadedFile(
            "logo.svg",
            b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
            content_type="image/svg+xml"))

        html = self.render_answers(answer)

        self.assertIn(f'<img class="question-media" src="{answer.response_file.url}"', html)
        self.assertIn(reverse("questions:answer_file_download", args=[answer.pk]), html)
        self.assertNotIn(f'href="{answer.response_file.url}"', html)

    def test_display__a_deleted_question_does_not_bring_the_direct_link_back(self):
        """A stored HTML answer keeps its download link after its question is deleted (#2559).

        ``QuestionSubmission.question`` is ``SET_NULL``, so the answer outlives the question,
        and a teacher can also untick the opt-in after the fact. Deciding from the question
        would start linking the stored file at its storage URL again in both cases, which is
        exactly the stored XSS this feature exists to prevent, so the stored file decides
        instead.
        """
        answer = self.answer()
        answer.question.delete()
        answer.refresh_from_db()
        self.assertIsNone(answer.question, "the answer must outlive its question")

        html = self.render_answers(answer)

        self.assertIn(reverse("questions:answer_file_download", args=[answer.pk]), html)
        self.assertNotIn(f'href="{answer.response_file.url}"', html)

    def test_display__an_ordinary_file_answer_is_unchanged(self):
        """A question that did not opt in still renders through question_file.html.

        Only script-capable answers are diverted, so an image answer keeps the inline preview
        and the direct link it has always had.
        """
        image_question = baker.make(
            Question, quest=self.quest, ordinal=2, type="file_upload", allowed_file_type="image",
        )
        submission = baker.make(QuestSubmission, quest=self.quest, user=self.test_student)
        answer = baker.make(
            QuestionSubmission, quest_submission=submission, question=image_question,
            response_file=SimpleUploadedFile("photo.png", b"png-bytes", content_type="image/png"),
        )

        html = self.render_answers(answer)

        self.assertIn(f'href="{answer.response_file.url}"', html)
        self.assertNotIn(reverse("questions:answer_file_download", args=[answer.pk]), html)


class SolutionFileDownloadViewTest(ByteDeckTenantTestCase):
    """A question's solution file is handed to staff as a download (#2924)."""

    @classmethod
    def setUpClass(cls):
        """Redirect MEDIA_ROOT to a temp directory, deleted along with the class, as
        AnswerFileDownloadViewTest does: these tests store real files."""
        cls._temp_media = tempfile.mkdtemp(prefix="test-media-solution-download-")
        cls._media_override = override_settings(MEDIA_ROOT=cls._temp_media)
        cls._media_override.enable()
        # registered before super(), so they run after the base class's own cleanups: LIFO
        cls.addClassCleanup(cls._media_override.disable)
        cls.addClassCleanup(shutil.rmtree, cls._temp_media, ignore_errors=True)
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        """A teacher, a student, and a quest."""
        cls.test_teacher = User.objects.create_user("test_teacher", password="password", is_staff=True)
        cls.test_student = User.objects.create_user("test_student", password="password")
        cls.quest = baker.make(Quest)

    def question(self, solution_file=None, ordinal=1):
        """A file question holding a stored solution file.

        Args:
            solution_file: the file to store; a small HTML page by default.
            ordinal (int): the question's place in the quest.

        Returns:
            Question: the question.
        """
        if solution_file is None:
            solution_file = SimpleUploadedFile("example.html", b"<h1>an example page</h1>", content_type="text/html")
        return baker.make(Question, quest=self.quest, ordinal=ordinal, type="file_upload", solution_file=solution_file)

    def test_solution_file_download__staff_get_the_file_as_an_attachment(self):
        """The solution downloads, rather than rendering in the browser: an HTML solution opened
        as a page would run its script in the marker's session."""
        question = self.question()
        self.client.force_login(self.test_teacher)

        response = self.client.get(reverse("questions:solution_file_download", args=[question.pk]))

        self.assertEqual(response.status_code, 200)
        disposition = response.headers["Content-Disposition"]
        self.assertIn("attachment", disposition)
        self.assertIn(os.path.basename(question.solution_file.name), disposition)
        self.assertEqual(b"".join(response.streaming_content), b"<h1>an example page</h1>")

    def test_solution_file_download__a_student_is_refused(self):
        """Solutions are for markers, so a student gets no copy."""
        question = self.question()
        self.client.force_login(self.test_student)

        response = self.client.get(reverse("questions:solution_file_download", args=[question.pk]))

        self.assertEqual(response.status_code, 403)

    def test_solution_file_download__a_question_with_no_solution_file_is_404(self):
        """Nothing to hand over, so the view refuses rather than failing on an empty file."""
        question = baker.make(Question, quest=self.quest, ordinal=1, type="file_upload")
        self.client.force_login(self.test_teacher)

        self.assert404("questions:solution_file_download", args=[question.pk])

    def test_solution_file_download__anonymous_redirects_to_login(self):
        """Login first, like every other staff view."""
        question = self.question()

        self.assertRedirectsLogin("questions:solution_file_download", args=[question.pk])

    def test_question_table__a_script_capable_solution_links_the_download_view_not_the_file(self):
        """The question table never points at a script-capable solution's storage URL (#2924)."""
        question = self.question()
        self.client.force_login(self.test_teacher)

        response = self.assert200("questions:list", kwargs={"quest_id": self.quest.id})

        self.assertContains(response, reverse("questions:solution_file_download", args=[question.pk]))
        self.assertNotContains(response, f'href="{question.solution_file.url}"')

    def test_question_table__an_svg_solution_is_shown_as_a_picture(self):
        """An SVG solution shows as a thumbnail through an <img>, where browsers run no script,
        and still downloads from its link."""
        question = self.question(SimpleUploadedFile(
            "logo.svg", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", content_type="image/svg+xml"))
        self.client.force_login(self.test_teacher)

        response = self.assert200("questions:list", kwargs={"quest_id": self.quest.id})

        self.assertContains(response, f'<img class="question-media-thumb" src="{question.solution_file.url}"')
        self.assertContains(response, reverse("questions:solution_file_download", args=[question.pk]))
        self.assertNotContains(response, f'href="{question.solution_file.url}"')

    def test_question_table__a_library_preview_names_a_script_capable_solution_without_a_link(self):
        """A Library preview shows a question from another schema, where its id names some other
        question, so a script-capable solution is named there without a download link, and
        without a link to where it is stored (#2924)."""
        question = self.question()

        html = render_to_string(
            "questions/snippets/question_table.html", {"questions": [question], "dont_edit_questions": True})

        self.assertIn(os.path.basename(question.solution_file.name), html)
        self.assertNotIn(reverse("questions:solution_file_download", args=[question.pk]), html)
        self.assertNotIn(question.solution_file.url, html)
