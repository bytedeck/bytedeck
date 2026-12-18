import os

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Max
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from django.views.generic import ListView, CreateView, UpdateView, DeleteView, View

from hackerspace_online.decorators import StaffMemberRequiredMixin, staff_member_required, xml_http_request_required
from tenant.views import NonPublicOnlyViewMixin, non_public_only_view
from quest_manager.models import Quest, QuestSubmission

from .forms import QuestionForm
from .models import Question, QuestionSubmission, QuestionType
from .utils import render_answer_file


class QuestionListView(NonPublicOnlyViewMixin, StaffMemberRequiredMixin, ListView):
    """Staff-only list of a quest's questions, with buttons to create each question type."""

    model = Question
    template_name = 'questions/question_list.html'
    context_object_name = 'questions'

    def get_queryset(self):
        """Only this quest's questions, in ordinal order (model Meta)."""
        return Question.objects.filter(quest_id=self.kwargs['quest_id'])

    def get_context_data(self, **kwargs):
        """Add the quest and the creatable question types."""
        context_data = super().get_context_data(**kwargs)
        context_data['quest'] = get_object_or_404(Quest, pk=self.kwargs['quest_id'])
        context_data['type_choices'] = QuestionType.choices
        return context_data


class QuestionNextUrlMixin:
    """Return to a ``next`` URL, when the request names one on this site, once the page is done.

    The quest form's Submission Questions section (#2971) links to the create, edit and delete
    pages with ``next`` set to the form, so a teacher working on a quest lands back in it. The
    page carries ``next`` from its link into its own post (``next_url`` in the context, for a
    hidden field and the Cancel button). Without one, the page returns to the quest's question
    list as it always has.
    """

    def get_next_url(self):
        """Return the request's ``next`` URL, or None if it names none or points off this site.

        Checked with ``url_has_allowed_host_and_scheme``, as Django's login view checks its own
        ``next``, so a crafted link can't use these pages to send a teacher to another site.

        Returns:
            str | None: the URL to return to, from the post or else the query string.
        """
        next_url = self.request.POST.get('next') or self.request.GET.get('next')
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={self.request.get_host()}, require_https=self.request.is_secure(),
        ):
            return next_url
        return None

    def get_context_data(self, **kwargs):
        """Add ``next_url``, for the page's hidden field and its Cancel button."""
        kwargs['next_url'] = self.get_next_url()
        return super().get_context_data(**kwargs)


class QuestionFormViewMixin:
    """Shared bits of the create and update views: both render QuestionForm for a
    question type that must be validated before the form is built."""

    template_name = 'questions/question_form.html'
    form_class = QuestionForm

    def get_question_type(self):
        """Return the validated question type this view operates on. Subclasses override."""
        raise NotImplementedError

    def get_form_kwargs(self):
        """Pass the question type through to QuestionForm."""
        kwargs = super().get_form_kwargs()
        kwargs['question_type'] = self.get_question_type()
        return kwargs


class QuestionCreateView(NonPublicOnlyViewMixin, StaffMemberRequiredMixin, QuestionNextUrlMixin, QuestionFormViewMixin, CreateView):
    """Staff-only creation of a question of the type named in the URL."""

    model = Question

    def get_question_type(self):
        """Return the type from the URL, or 404 if it isn't a supported question type."""
        question_type = self.kwargs['question_type']
        if question_type not in QuestionType.values:
            raise Http404(f"Question of type {question_type} not supported.")
        return question_type

    def get_context_data(self, **kwargs):
        """Add the quest, heading and submit-button label."""
        question_type_label = QuestionType(self.get_question_type()).label
        kwargs['heading'] = f'Create "{question_type_label}" Question'
        kwargs['quest'] = get_object_or_404(Quest, pk=self.kwargs['quest_id'])
        kwargs['submit_btn_value'] = 'Create'
        return super().get_context_data(**kwargs)

    def form_valid(self, form):
        """Attach the new question to the URL's quest, at the next ordinal."""
        quest = get_object_or_404(Quest, pk=self.kwargs['quest_id'])
        form.instance.quest = quest
        form.instance.ordinal = Question.next_ordinal(quest)
        return super().form_valid(form)

    def get_success_url(self):
        """Back to ``next``, if the page was given one, otherwise to the quest's question list."""
        return self.get_next_url() or reverse('questions:list', kwargs={'quest_id': self.kwargs['quest_id']})


class QuestionQuestScopedMixin:
    """Scope single-object views to the quest named in the URL, so a question can only be
    addressed through its own quest's URLs."""

    def get_queryset(self):
        """Only questions of the URL's quest."""
        return Question.objects.filter(quest_id=self.kwargs['quest_id'])


class QuestionUpdateView(
    NonPublicOnlyViewMixin, StaffMemberRequiredMixin, QuestionQuestScopedMixin, QuestionNextUrlMixin, QuestionFormViewMixin, UpdateView,
):
    """Staff-only editing of an existing question (its type is fixed at creation)."""

    model = Question

    def get_question_type(self):
        """The existing question's type (not user-supplied). self.object is already set by
        UpdateView.get()/post() before the form is built."""
        return self.object.type

    def get_context_data(self, **kwargs):
        """Add the quest, heading and submit-button label."""
        kwargs['heading'] = f'Update "{self.object.get_type_display()}" Question'
        kwargs['update_view'] = True
        kwargs['quest'] = self.object.quest
        kwargs['submit_btn_value'] = 'Update'
        return super().get_context_data(**kwargs)

    def get_success_url(self):
        """Back to ``next``, if the page was given one, otherwise to the quest's question list."""
        return self.get_next_url() or self.object.get_list_url()


class QuestionDeleteView(NonPublicOnlyViewMixin, StaffMemberRequiredMixin, QuestionQuestScopedMixin, QuestionNextUrlMixin, DeleteView):
    """Staff-only deletion of a question, with confirmation page.

    Students' existing answers survive (QuestionSubmission.question is SET_NULL) so markers
    can still see what was submitted before the question was removed.
    """

    model = Question
    template_name = 'questions/question_confirm_delete.html'

    def get_success_url(self):
        """Back to ``next``, if the page was given one, otherwise to the quest's question list."""
        return self.get_next_url() or reverse('questions:list', kwargs={'quest_id': self.kwargs['quest_id']})


def render_question_table(request, quest, in_quest_form=False):
    """Render the quest's questions as the page that asked shows them.

    The server re-renders the snippet the page was built from, so the order and which
    arrows are disabled at the ends of the list stay decided in one place. Working that
    out in JavaScript instead would be a second copy of the same rule, free to drift.

    Args:
        request (HttpRequest): the current request, so the template renders with the same
            context processors the page uses.
        quest (Quest): the quest whose questions to render.
        in_quest_form (bool): draw the table as the quest form's Submission Questions
            section does (#2971), rather than as the question list does.

    Returns:
        str: the rendered table.
    """
    return render_to_string(
        'questions/snippets/question_table.html',
        {
            'quest': quest,
            'questions': Question.objects.filter(quest_id=quest.id),
            # This table replaces one on a page that binds the move handler, so it needs
            # the arrows the snippet otherwise withholds. Without this a reorder would
            # work once and then hand back a table with nothing left to click (#2568).
            'can_reorder_questions': True,
            'in_quest_form': in_quest_form,
        },
        request=request,
    )


class QuestionTableView(NonPublicOnlyViewMixin, StaffMemberRequiredMixin, View):
    """Staff-only GET of a quest's question table as saved, as JSON, for the reorder script.

    The script redraws the table from each move's answer. When a move gets no answer, the move
    may have been made anyway, and the page goes on showing the order from before it; the next
    move would then swap its question with the saved neighbour rather than the one on screen. So
    before posting another move the script redraws the table from here (#2971).
    """

    http_method_names = ['get']

    def get(self, request, *args, **kwargs):
        """Render the quest's questions in their saved order.

        Args:
            request (HttpRequest): the request. An ``in_quest_form`` value of ``1`` asks for the
                table as the quest form draws it.
            *args: unused, passed through from the URL resolver.
            **kwargs: URL keywords; ``quest_id`` names the quest.

        Returns:
            JsonResponse: the rendered table under ``question_table_html``.

        Raises:
            Http404: if the quest doesn't exist.
        """
        # archived quests too: one archived while its form is open still needs its table
        quest = get_object_or_404(Quest.objects.all_including_archived(), pk=self.kwargs['quest_id'])
        in_quest_form = request.GET.get('in_quest_form') == '1'
        return JsonResponse({'question_table_html': render_question_table(request, quest, in_quest_form)})


class QuestionMoveView(
    NonPublicOnlyViewMixin, StaffMemberRequiredMixin, QuestionQuestScopedMixin, View,
):
    """Staff-only POST endpoint that moves a question up or down within its quest's ordering.

    Students see a quest's questions in ascending ``ordinal`` order, so reordering is just
    swapping ordinals. The question swaps with the nearest question in the requested direction;
    ordinals aren't necessarily contiguous (deleting a question leaves a gap), so the neighbour is
    found by ordering rather than by ``ordinal ± 1``. Moving the first question up or the last
    question down is a no-op.

    There are two ways to ask for a move. The question list, and the quest form's Submission
    Questions section, post one in the background and swap the answer into the page, which
    keeps the teacher's place in a long list across the several clicks a reorder takes (#2216):
    that request gets the re-rendered table as JSON, drawn for the quest form when the post
    says ``in_quest_form`` (#2971). A plain form post gets a redirect to the list, which is the
    path a browser running no JavaScript takes on the list.
    """

    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        """Swap the question's ordinal with its up/down neighbour (if any), then show the list.

        Args:
            request (HttpRequest): the move request. An ``X-Requested-With`` header of
                ``XMLHttpRequest`` asks for the table back instead of a redirect, and an
                ``in_quest_form`` value of ``1`` for the table as the quest form draws it.
            *args: unused, passed through from the URL resolver.
            **kwargs: URL keywords; ``pk`` names the question and ``direction`` (which must be
                'up' or 'down') the way to move it.

        Returns:
            JsonResponse | HttpResponseRedirect: the re-rendered question table under
            ``question_table_html`` for an AJAX caller, otherwise a redirect to the list.

        Raises:
            Http404: if ``direction`` is neither 'up' nor 'down', or the question is not one of
                this quest's.
        """
        direction = self.kwargs['direction']
        if direction not in ('up', 'down'):
            raise Http404(f"Cannot move a question '{direction}'.")

        # get_queryset() (QuestionQuestScopedMixin) scopes to the URL's quest, so a question
        # can only be moved through its own quest's URL.
        question = get_object_or_404(self.get_queryset(), pk=self.kwargs['pk'])
        siblings = Question.objects.filter(quest_id=question.quest_id)
        if direction == 'up':
            neighbour = siblings.filter(ordinal__lt=question.ordinal).order_by('-ordinal').first()
        else:
            neighbour = siblings.filter(ordinal__gt=question.ordinal).order_by('ordinal').first()

        if neighbour is not None:
            self._swap_ordinals(question, neighbour)

        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            in_quest_form = request.POST.get('in_quest_form') == '1'
            return JsonResponse({'question_table_html': render_question_table(request, question.quest, in_quest_form)})

        return redirect('questions:list', quest_id=question.quest_id)

    @staticmethod
    def _swap_ordinals(question, neighbour):
        """Swap two questions' ordinals inside a transaction, parking one at a temporary
        out-of-range ordinal first so the (quest, ordinal) unique constraint is never violated
        mid-swap (Postgres enforces it per statement, not just at commit)."""
        question_ordinal, neighbour_ordinal = question.ordinal, neighbour.ordinal
        # a value guaranteed not to collide with any existing ordinal in this quest
        temp_ordinal = Question.objects.filter(quest_id=question.quest_id).aggregate(Max('ordinal'))['ordinal__max'] + 1
        with transaction.atomic():
            question.ordinal = temp_ordinal
            question.full_clean()
            question.save()
            neighbour.ordinal = question_ordinal
            neighbour.full_clean()
            neighbour.save()
            question.ordinal = neighbour_ordinal
            question.full_clean()
            question.save()


@non_public_only_view
@login_required
def answer_file_download(request, pk):
    """Hand a script-capable answer to the viewer as a download instead of opening it in the site.

    A question whose teacher ticked the script-capable opt-in accepts HTML or SVG, which a
    browser will happily run scripts from if it navigates to them, in whatever origin serves
    them. Linking such an answer straight at its storage URL is how a student's file ends up
    executing in their marker's session. Everything the app links goes through here instead,
    and this responds with ``Content-Disposition: attachment``, so following the link saves the
    file rather than rendering it (#2559).

    Args:
        request (HttpRequest): the request.
        pk (int): id of the ``QuestionSubmission`` whose ``response_file`` to serve.

    Returns:
        FileResponse: the stored file, as an attachment.

    Raises:
        Http404: if the answer has no file, or the viewer is neither its owner nor staff.
    """
    answer = get_object_or_404(QuestionSubmission, pk=pk)
    if not answer.response_file:
        raise Http404("That answer doesn't have a file.")
    if not (request.user.is_staff or answer.quest_submission.user == request.user):
        raise Http404("I don't think you're supposed to be here....")

    return FileResponse(
        answer.response_file.open("rb"),
        as_attachment=True,
        filename=os.path.basename(answer.response_file.name),
    )


@xml_http_request_required
@non_public_only_view
@login_required
@require_POST
def ajax_delete_draft_answer_file(request, pk):
    """Remove the file saved with one of the requesting student's draft answers (#2925).

    A file question's answer is saved as soon as the student chooses a file, so one chosen by
    mistake is already stored: this is how they take it back without choosing another, which
    is the only way out on an optional question.

    Only a draft answer reaches here. The lookup requires the answer to be unpublished and its
    submission to be one of the requesting user's, still in progress (holding a draft comment):
    completing a submission publishes its answers, so an answer the teacher can already see is
    a 404, as is any other student's.

    Args:
        request: the POST, sent by the submission page as XHR.
        pk: pk of the QuestionSubmission whose file to remove.

    Returns:
        JsonResponse: ``answer_file_html``, the answer's saved file as it now stands (nothing),
        for the page to render in place of the old one.

    Raises:
        Http404: for an answer that is not one of this user's drafts, or that holds no file.
    """
    # Under a lock on the submission row, as the draft attachment delete is, because the
    # student can submit the quest at the same moment: completing publishes the answers with
    # an UPDATE made under the same lock. So either the answer is still a draft for as long as
    # this takes, or the completion got there first and the lookup below finds nothing.
    # of=("self",) and include_related=False for the reasons the draft save gives.
    with transaction.atomic():
        submission = QuestSubmission.objects.get_queryset(include_related=False).select_for_update(
            of=("self",)
        ).filter(
            question_submissions=pk, user=request.user, draft_comment__isnull=False,
        ).first()
        answer = None
        if submission is not None:
            answer = QuestionSubmission.objects.filter(
                pk=pk, quest_submission=submission, comment__isnull=True,
            ).first()
        if answer is None or not answer.response_file:
            raise Http404("No such file on one of your draft answers.")

        # The row inside the transaction, the stored file only once that commits, for the
        # reasons the draft attachment delete gives: storage is not transactional.
        storage, file_name = answer.response_file.storage, answer.response_file.name
        answer.response_file = None
        answer.full_clean()
        # only the file, as the draft save writes it (#2565)
        answer.save(update_fields=["response_file", "datetime_last_edit"])
        transaction.on_commit(lambda: storage.delete(file_name))
        return JsonResponse({"answer_file_html": render_answer_file(answer)})


@non_public_only_view
@staff_member_required
def solution_file_download(request, pk):
    """Hand a question's solution file to staff as a download instead of opening it in the site.

    A solution file can be of any type, HTML and SVG included, so a teacher can show the marker
    an example in the format the students answer in (#2924). Those are linked through here for
    the reason a script-capable answer is (see `answer_file_download`): followed, the link saves
    the file rather than rendering it in the marker's session. Solutions are for markers, so
    only staff get one.

    Args:
        request (HttpRequest): the request.
        pk (int): id of the ``Question`` whose ``solution_file`` to serve.

    Returns:
        FileResponse: the stored file, as an attachment.

    Raises:
        Http404: if the question has no solution file.
    """
    question = get_object_or_404(Question, pk=pk)
    if not question.solution_file:
        raise Http404("That question doesn't have a solution file.")

    return FileResponse(
        question.solution_file.open("rb"),
        as_attachment=True,
        filename=os.path.basename(question.solution_file.name),
    )


@xml_http_request_required
@non_public_only_view
@staff_member_required
@require_POST
def ajax_mark_answer(request, pk):
    """Mark one answer of a submission awaiting review wrong, or take the mark back (#2933).

    The X beside an answer in the marking table posts here, and the mark is saved at once, so it
    works wherever the table is shown: the submission page and the Approvals tab's preview. It
    stays with staff until the quest is returned or approved, which turns it into the check or
    X the student sees (`questions.utils.finalize_answer_marks`).

    Args:
        request: the POST, sent as XHR, with `wrong` "true" to mark the answer wrong and
            anything else to unmark it.
        pk: pk of the QuestionSubmission to mark.

    Returns:
        JsonResponse: `marked_wrong`, the answer's mark as it now stands.

    Raises:
        Http404: for an answer that can't be marked any more, or never could: one already
            marked, one from an earlier hand-in, or one whose submission isn't awaiting review.
    """
    answer = get_object_or_404(QuestionSubmission.objects.select_related("quest_submission"), pk=pk)
    if not answer.awaiting_mark:
        raise Http404("That answer can't be marked now.")

    wrong = request.POST.get("wrong") == "true"
    # Written in one statement, and only while the answer is still unmarked. A teacher can return
    # or approve the quest between the check above and this write (another tab, another teacher),
    # and that sets the marks from `marked_wrong` as it then stood: a later write here would leave
    # the X saying one thing and the mark the student sees another. Only the mark is written, too:
    # the student's answer itself is not this request's to touch.
    updated = QuestionSubmission.objects.filter(pk=answer.pk, is_correct__isnull=True).update(
        marked_wrong=wrong, datetime_last_edit=timezone.now(),
    )
    if not updated:
        raise Http404("That answer can't be marked now.")
    return JsonResponse({"marked_wrong": wrong})
