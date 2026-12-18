from django import forms
from django.core.exceptions import ValidationError

from bootstrap_datepicker_plus.widgets import DatePickerInput, TimePickerInput
from crispy_forms.bootstrap import Accordion, AccordionGroup
from crispy_forms.helper import FormHelper
from crispy_forms.layout import HTML, Div, Layout
from django_select2.forms import ModelSelect2MultipleWidget, ModelSelect2Widget, Select2Widget

from badges.models import Badge
from bytedeck_summernote.widgets import ByteDeckSummernoteSafeInplaceWidget, ByteDeckSummernoteAdvancedInplaceWidget
from comments.sanitize import sanitize_comment_html
from competencies.forms import QuestCompetenciesFormMixin
from utilities.fields import ALL_SCRIPT_CAPABLE_TYPES, RestrictedMultiFileFormField
from tags.forms import BootstrapTaggitSelect2Widget

from courses.forms import XPCourseChoiceMixin
from courses.models import CourseStudent

from .models import Category, Quest, CommonData, QuestSubmission


#: Quest fields a student TA may not set. A TA works on drafts, so whether a quest is
#: visible to students (``published``), who may keep editing it (``editor``), whether it is
#: filed away (``archived``) and whether it escapes course enrolment
#: (``available_outside_course``) all stay with the teacher.
TA_RESTRICTED_QUEST_FIELDS = ('published', 'editor', 'archived', 'available_outside_course')


def remove_layout_fields(layout_object, field_names):
    """Remove the named fields from a crispy-forms layout tree, in place.

    Used when a form subclass drops fields the shared layout still names, so crispy is
    never asked to render a field the form does not have.

    Args:
        layout_object: a crispy ``Layout`` (or any nested layout object). Objects without
            a ``fields`` list, such as ``HTML``, are left alone.
        field_names: an iterable of field names to drop wherever they appear in the tree.

    Returns:
        None. The layout is modified in place.
    """
    fields = getattr(layout_object, 'fields', None)
    if fields is None:
        return

    layout_object.fields = [
        field for field in fields
        if not (isinstance(field, str) and field in field_names)
    ]
    for child in layout_object.fields:
        remove_layout_fields(child, field_names)


class BadgeLabel:
    def label_from_instance(self, obj):
        return f"{str(obj)} ({obj.xp} XP)"


class BadgeSelect2MultipleWidget(BadgeLabel, ModelSelect2MultipleWidget):

    def __init__(self, *args, **kwargs):
        """ Despite what Select2 and django-select2 docs tell you. You cant actually change the default setting in javascript.
        For now modify the `attrs` variable to set default attributes
        """
        attrs = kwargs.get('attrs', {})
        # As of `django-select2 7.1.2`, Select2 by default now has a minimum input length of 2.
        attrs.setdefault('data-minimum-input-length', '0')
        kwargs['attrs'] = attrs

        super().__init__(*args, **kwargs)


class CampaignChoiceField(forms.ModelChoiceField):
    """A choice of campaign that labels each one with its title_with_status, so an unpublished
    campaign reads "(unpublished)" in the dropdown."""

    def label_from_instance(self, obj):
        """Label a campaign with its title, marked "(unpublished)" when it isn't published.

        Args:
            obj: the ``Category`` being offered.

        Returns:
            str: the option's label.
        """
        return obj.title_with_status


class QuestForm(QuestCompetenciesFormMixin, forms.ModelForm):
    # Whether the layout has the Submission Questions section (#2971): only staff may manage
    # questions, so TAQuestForm turns it off.
    questions_section = True

    new_quest_prerequisite = forms.ModelChoiceField(
        # to_field_name="name",
        required=False,
        queryset=Quest.objects.all(),
        widget=ModelSelect2Widget(
            model=Quest,
            search_fields=['name__icontains'],
            attrs={'data-minimum-input-length': 0, 'data-theme': 'bootstrap'},
        ),
    )

    new_badge_prerequisite = forms.ModelChoiceField(
        # to_field_name="name",
        required=False,
        queryset=Badge.objects.all(),
        widget=ModelSelect2Widget(
            model=Badge,
            search_fields=['name__icontains'],
            attrs={'data-minimum-input-length': 0, 'data-theme': 'bootstrap'},
        ),
    )

    # Declared here rather than generated from the model, so Meta.widgets doesn't reach it: its
    # searchable dropdown is set on the field itself. It offers every campaign, published or not,
    # because a teacher adds quests to a campaign before publishing it, and editing a quest in an
    # unpublished campaign must keep it there (#2965); the unpublished ones are marked.
    campaign = CampaignChoiceField(
        queryset=Category.objects.all(),
        required=False,
        widget=Select2Widget(attrs={'data-theme': 'bootstrap'}),
    )

    class Meta:
        model = Quest
        fields = ('name', 'published', 'xp', 'xp_can_be_entered_by_students', 'icon', 'short_description',
                  'verification_required', 'instructions',
                  'campaign', 'common_data', 'submission_details', 'instructor_notes', 'quick_reply',
                  'repeat_per_semester', 'max_repeats', 'max_xp', 'hours_between_repeats',
                  'map_transition', 'tags',
                  'new_quest_prerequisite',
                  'new_badge_prerequisite',
                  'specific_teacher_to_notify', 'blocking',
                  'hideable', 'sort_order', 'date_available', 'time_available', 'date_expired', 'time_expired',
                  'available_outside_course', 'archived', 'editor', 'competency_self_assessment')

        date_options = {
            'showMeridian': False,
            # 'todayBtn': True,
            'todayHighlight': True,
            # 'minuteStep': 5,
            'pickerPosition': 'bottom-left',
        }

        time_options = {
            'pickerPosition': 'bottom-left',
            'maxView': 0,
        }

        widgets = {
            'instructions': ByteDeckSummernoteAdvancedInplaceWidget(),
            'submission_details': ByteDeckSummernoteAdvancedInplaceWidget(),
            'instructor_notes': ByteDeckSummernoteAdvancedInplaceWidget(),

            'date_available': DatePickerInput(),

            'time_available': TimePickerInput(),
            'date_expired': DatePickerInput(),
            'time_expired': TimePickerInput(),

            # Searchable dropdowns. Their options come with the page, so each field keeps its
            # queryset: active Common Quest Info only, and staff only for the teacher to notify.
            'common_data': Select2Widget(attrs={'data-theme': 'bootstrap'}),
            'specific_teacher_to_notify': Select2Widget(attrs={'data-theme': 'bootstrap'}),

            'tags': BootstrapTaggitSelect2Widget(attrs={'data-theme': 'bootstrap'})
        }

    def __init__(self, *args, **kwargs):
        """Build the quest form's crispy layout.

        Beyond the model fields, the layout carries the form's action buttons (cancel and submit,
        repeated top and bottom) and links out to the two parts of a quest configured on their own
        pages: prerequisites and submission questions. Both of those need a saved quest to attach
        to, so on the create form the prerequisites button is a disabled placeholder explaining
        why, and the questions button saves the new quest and goes on to its questions. The
        questions are also listed in the form's Submission Questions section (when
        ``questions_section`` is set), to manage without leaving the quest. When the deck has
        competencies enabled, the competency fields (QuestCompetenciesFormMixin) follow the tags.

        Args:
            *args: positional arguments passed through to ``forms.ModelForm``.
            **kwargs: keyword arguments passed through to ``forms.ModelForm``.
        """
        super().__init__(*args, **kwargs)

        self.fields['common_data'].label = 'Common Quest Info'
        self.fields['common_data'].queryset = CommonData.objects.filter(active=True)
        competency_layout = self.add_competency_fields()

        cancel_btn = '<a href="{{ cancel_url }}" role="button" class="btn btn-danger">Cancel</a> '
        submit_btn = '<input type="submit" value="{{ submit_btn_value }}" class="btn btn-success"/> '

        prereqs_btn = '{% if object.id %}<a role="button" class="btn btn-default" href="{% url \'quests:quest_prereqs_update\' object.id %}">' \
            'Edit Prerequisites</a>' \
            '{% else %}<button type="button" class="btn btn-default" disabled title="You need to create this new quest first, ' \
            'before you can add prerequisites.">Edit Prerequisites</button>' \
            '{% endif %} '

        # Link to the questions' own page from the form where the rest of the quest is configured
        # (#2347); the detail page's "Submission Questions" panel is the other way in. A new quest
        # has no questions page yet, so its button saves it and opens the form's Submission
        # Questions section (QuestCreate.get_success_url, #2971), offered only by a form that has
        # that section (staff who are also TAs get TAQuestForm, which doesn't). Staff-only,
        # because every view in the questions app requires staff and TAQuestForm inherits this
        # layout, so an unguarded button would 403 for a TA.
        add_questions_btn = '<button type="submit" name="add_questions" class="btn btn-default">Create and Add Questions</button>' \
            if self.questions_section else ''
        questions_btn = '{% if request.user.is_staff %}' \
            '{% if object.id %}<a role="button" class="btn btn-default" href="{% url \'questions:list\' object.id %}">' \
            'Manage Questions</a>' \
            '{% else %}' + add_questions_btn + \
            '{% endif %}' \
            '{% endif %}'

        # The quest's questions, managed from the form (#2971); see quest_form_questions.html.
        # The section's id is the fragment the question pages return to.
        questions_group = [
            AccordionGroup(
                "Submission Questions",
                HTML("{% include 'quest_manager/snippets/quest_form_questions.html' %}"),
                css_id='submission-questions',
                active=False,
                template='crispy_forms/bootstrap3/accordion-group.html',
            ),
        ] if self.questions_section else []

        self.helper = FormHelper()
        self.helper.layout = Layout(
            HTML(cancel_btn),
            HTML(submit_btn),
            HTML(prereqs_btn),
            HTML(questions_btn),
            Div(
                'name',
                'xp',
                'xp_can_be_entered_by_students',
                'published',
                'verification_required',
                'icon',
                'short_description',
                'instructions',
                'submission_details',
                'instructor_notes',
                'campaign',
                'common_data',
                'max_repeats',
                'hours_between_repeats',
                'tags',
                *competency_layout,
                'quick_reply',
                Accordion(
                    *questions_group,
                    AccordionGroup(
                        "Basic Prerequisites",
                        # TODO This code should be combined with its use in quest_detail_content.html
                        HTML(
                            "<div class='help-block'><p>If you only want to set a single quest and/or badge as a prerequisite, you can set them here."
                            "{% if object.id %} Note that this will overwrite any current prerequisites that are set. </p><p>{% endif %} "
                            "For more advanced prerequisite options you will need to "
                            "{% if request.user.profile.is_TA %} ask a teacher to set them up for you. "
                            "{% elif not object.id %} save this new quest first."
                            "{% else %}use the <a href='{% url \"quests:quest_prereqs_update\" object.id %}'>Advanced Prerequisites Form</a>."
                            "{% endif %}</p></div>"
                            "<div>Current Prerequisites:</div>"
                            "{% include 'prerequisites/current_prereq_list.html' %}",
                        ),
                        'new_quest_prerequisite',
                        'new_badge_prerequisite',
                        active=False,
                        template='crispy_forms/bootstrap3/accordion-group.html',
                    ),
                    AccordionGroup(
                        "Advanced",
                        'map_transition',
                        'max_xp',
                        'repeat_per_semester',
                        'specific_teacher_to_notify',
                        'blocking',
                        'hideable',
                        'sort_order',
                        'date_available',
                        'time_available',
                        'date_expired',
                        'time_expired',
                        'available_outside_course',
                        'editor',
                        active=False,
                        template='crispy_forms/bootstrap3/accordion-group.html',
                    ),
                ),
                HTML(cancel_btn),
                HTML(submit_btn),
                style="margin-top: 10px;"
            )
        )

    def clean(self):
        cleaned_data = super().clean()

        # make sure blocking quests are not hideable
        blocking = cleaned_data.get('blocking')
        hideable = cleaned_data.get('hideable')

        if blocking and hideable:
            # both fields are valid so far and are True
            raise ValidationError(
                "Blocking quests cannot be Hideable.  In the Advanced section "
                "either turn Hidable off or turn Blocking off."
            )

        # make sure repeat_per_semester isn't combined with unlimited repeats (issue #1531):
        # unlimited repeats never run out, so a per-semester reset would do nothing, and the
        # combination made the quest never repeatable, causing 404s for returning students.
        max_repeats = cleaned_data.get('max_repeats')
        repeat_per_semester = cleaned_data.get('repeat_per_semester')

        if max_repeats == -1 and repeat_per_semester:
            raise ValidationError(
                "A quest with unlimited repeats (Max Repeats = -1) cannot also use "
                "'Repeat per semester', because unlimited repeats never run out and a "
                "new semester would have nothing to reset. Either set Max Repeats to "
                "the number of repeats allowed each semester, or turn off 'Repeat per "
                "semester' (in the Advanced section) to keep unlimited repeats."
            )


class TAQuestForm(QuestForm):
    """QuestForm for a student TA, with the fields a TA may not set left off the form entirely.

    Those fields (``TA_RESTRICTED_QUEST_FIELDS``) are not bound, so a hand-made POST cannot
    reach them: an unbound field is one a ``ModelForm`` never writes to its instance. Editing
    therefore leaves whatever the teacher set in place, and creating falls back to the model
    defaults. ``QuestFormViewMixin.form_valid`` still forces ``published`` and ``editor`` for a
    TA, which keeps a TA's quest a draft of their own no matter which form or view saved it.
    """

    # a TA can't manage questions (every questions view is staff-only)
    questions_section = False

    class Meta(QuestForm.Meta):
        fields = tuple(f for f in QuestForm.Meta.fields if f not in TA_RESTRICTED_QUEST_FIELDS)

    def __init__(self, *args, **kwargs):
        """Build the TA form, then drop the restricted fields from the inherited layout.

        Args:
            *args: positional arguments passed through to ``QuestForm``.
            **kwargs: keyword arguments passed through to ``QuestForm``.
        """
        super().__init__(*args, **kwargs)
        # QuestForm's layout names fields this form doesn't have, so take them back out
        remove_layout_fields(self.helper.layout, TA_RESTRICTED_QUEST_FIELDS)


class SanitizeCommentTextMixin:
    """Sanitizes HTML entered in a form's `comment_text` field.

    Comment text is written by anyone, including students, and is rendered with |safe,
    so it must be sanitized or an injected script runs for whoever reads the comment
    (issue #1343). It carries rich HTML from the Summernote editor, so the sanitizer is
    an allow-list rather than a blanket escape: legitimate formatting survives while
    scripts and event-handler attributes do not (issue #2113).

    Every form with a `comment_text` field needs this, the Summernote-backed ones
    included. The Summernote "Safe" widget bleaches on its way in but allows every
    attribute (see `ByteDeckSummernoteSafeInplaceWidget.value_from_datadict`), so it
    stops a `<script>` tag and not an `onerror=`.
    """

    def clean_comment_text(self):
        """Return the submitted ``comment_text`` sanitized to safe HTML for storage/display."""
        return sanitize_comment_html(self.cleaned_data.get('comment_text', ''))


class SubmissionForm(XPCourseChoiceMixin, SanitizeCommentTextMixin, forms.Form):
    comment_text = forms.CharField(label='', required=False, widget=ByteDeckSummernoteSafeInplaceWidget())

    # label, help text, widget and choices all come from XPCourseChoiceMixin, so the question
    # is worded the same here as it is when a teacher grants a badge
    registration = forms.ModelChoiceField(queryset=CourseStudent.objects.none(), required=False)

    # The comment's attachments take web files (SVG, HTML, XML, MHTML) as well as everything
    # else. This is the general "hand in your work" box, which whole cohorts of existing quests
    # ask for a page or a drawing through, and refusing those types here stopped students
    # handing that work in at all. A file question is the place to ask for one type rather than
    # any, and that is where the narrower rule lives: its "Also allow file types that can carry
    # a script" box is off by default, so a question asking for an image still takes only images.
    #
    # The cost is that an attachment here is linked at its storage URL and opens in the page, so
    # a student can hand in a file that runs their script in the session of whoever opens it,
    # usually their teacher. Serving these as downloads instead, the way a question's file answer
    # already is, is the graceful version of the restriction and is tracked separately (#2726).
    attachments = RestrictedMultiFileFormField(
        required=False,
        max_upload_size=16777216,
        script_capable_types=ALL_SCRIPT_CAPABLE_TYPES,
        label="Attach files",
        # Says what the list above the button does not: the limits, and that a file is stored
        # the moment it is chosen rather than when the quest is handed in (#2749).
        help_text=(
            "Hold <kbd>Ctrl</kbd> to select multiple files, 16MB limit per file. "
            "They are saved with your draft as soon as you choose them."
        ),
    )


class SubmissionFormCustomXP(SubmissionForm):
    xp_requested = forms.IntegerField(
        label="Requested XP",
        required=True,
        help_text="You need to request an XP value for this submission."
    )

    def __init__(self, *args, **kwargs):
        """Set the field's suggested minimum, and hold it to what the submission can store.

        Args:
            *args: positional arguments passed through to ``SubmissionForm``.
            **kwargs: keyword arguments passed through to ``SubmissionForm``, plus
                ``minimum_xp``, the quest's XP, as the field's ``min``.
        """
        minimum_xp = kwargs.pop('minimum_xp', 0)
        super().__init__(*args, **kwargs)
        self.fields['xp_requested'].widget.attrs['min'] = minimum_xp
        # The number is saved to QuestSubmission.xp_requested, a PositiveIntegerField, so it has
        # to be one that column can hold: a negative number, or one past the database's integer
        # range, fails on save with a server error. The model field's own validators turn it
        # into an error beside the field instead.
        self.fields['xp_requested'].validators.extend(QuestSubmission._meta.get_field('xp_requested').validators)


class SubmissionFormStaff(SubmissionForm):
    # Queryset needs to be set on creation in __init__(), otherwise bad stuff happens upon initial migration
    awards = forms.ModelMultipleChoiceField(queryset=None, label='Grant Awards', required=False)

    def __init__(self, *args, **kwds):
        super().__init__(*args, **kwds)

        self.fields['awards'].queryset = Badge.objects.all_manually_granted()
        self.fields['awards'].widget = BadgeSelect2MultipleWidget(
            model=Badge,
            queryset=Badge.objects.all_manually_granted(),
            search_fields=[
                'name__icontains',
            ],
            attrs={'data-theme': 'bootstrap'}
        )


class SubmissionReplyForm(SanitizeCommentTextMixin, forms.Form):
    comment_text = forms.CharField(label='Reply', widget=forms.Textarea(attrs={'rows': 2}))


class BadgeModelChoiceField(BadgeLabel, forms.ModelChoiceField):
    pass


class SubmissionQuickReplyForm(SanitizeCommentTextMixin, forms.Form):
    """A teacher's reply to one quest submission, rendered once per row on the approvals page."""

    comment_text = forms.CharField(
        label='', required=False,
        # autocomplete="off" asks the browser not to remember what was typed here. Replies are
        # written about one specific submission, so a browser refilling the box on a reload is
        # never what a teacher wants, and the approvals list is rebuilt on every load (#2685).
        widget=forms.Textarea(attrs={'rows': 2, 'autocomplete': 'off'}),
    )
    # Queryset needs to be set on creation in __init__(), otherwise bad stuff happens upon initial migration
    award = BadgeModelChoiceField(queryset=None, label='Grant an Award', required=False)

    def __init__(self, *args, award_choices=None, **kwds):
        """Build the form, optionally reusing an award list that has already been fetched.

        Args:
            *args: positional arguments passed through to ``forms.Form``.
            **kwds: keyword arguments passed through to ``forms.Form``.
            award_choices: the `(value, label)` pairs to offer in the award select, from
                `build_award_choices()`. `Badge.objects.all_manually_granted()` costs a
                prerequisite count per badge, so a page rendering one of these per row fetches
                the list once and hands the same pairs to every row. This sets the select's
                options only, which is all a form being rendered needs; a form that has to
                clean a submitted award leaves it out and gets the queryset that validates it.

        Returns:
            None.
        """
        super().__init__(*args, **kwds)
        if award_choices is None:
            self.fields['award'].queryset = Badge.objects.all_manually_granted()
        else:
            # Assigning .queryset instead would re-run the query for every row: ModelChoiceField
            # copies what it is given, and the copy carries no result cache.
            self.fields['award'].choices = award_choices

    @classmethod
    def build_award_choices(cls):
        """Fetch the award select's options once, for a page that renders many of these forms.

        Returns:
            list[tuple]: `(value, label)` pairs to pass back in as `award_choices`.
        """
        return list(cls().fields['award'].choices)


class SubmissionQuickReplyFormStudent(XPCourseChoiceMixin, SanitizeCommentTextMixin, forms.Form):
    comment_text = forms.CharField(label='', required=False, widget=forms.Textarea(attrs={'rows': 2}))

    # label, help text, widget and choices all come from XPCourseChoiceMixin, so the question
    # is worded the same here as it is when a teacher grants a badge
    registration = forms.ModelChoiceField(queryset=CourseStudent.objects.none(), required=False)


class CommonDataForm(forms.ModelForm):

    class Meta:
        model = CommonData
        fields = "__all__"
        widgets = {
            "instructions": ByteDeckSummernoteSafeInplaceWidget()
        }
