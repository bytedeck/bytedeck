import uuid
import json
import datetime

from collections import namedtuple

from django.db import IntegrityError, transaction
from django.conf import settings
from django.contrib.contenttypes.fields import GenericRelation
from django.core.exceptions import ObjectDoesNotExist, MultipleObjectsReturned
from django.db import models
from django.db.models import BooleanField, Count, DateTimeField, Exists, ExpressionWrapper, F, Max, OuterRef, Q, Sum
from django.db.models.functions import Greatest
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format, time_format

from siteconfig.models import SiteConfig

from badges.models import BadgeAssertion
from comments.models import Comment
from library.models import IsLibraryContentMixin
from prerequisites.models import Prereq, IsAPrereqMixin, HasPrereqsMixin, PrereqAllConditionsMet
from tags.models import TagsModelMixin


#: What a set of submissions is worth: `total`, the XP altogether, and `by_registration`, a
#: course registration id to XP map with None collecting everything left unassigned (issue #2440).
CappedXP = namedtuple('CappedXP', ['total', 'by_registration'])


def split_capped_xp_by_registration(rows):
    """Divide per-(quest, registration) XP sums into a per-registration total, capping each quest first.

    A quest's `max_xp` caps what it can ever be worth, however many times it was repeated, so
    the cap applies to the quest as a whole before the total is split up: a student who spread
    one repeatable quest's submissions across two courses must not earn more from it than a
    student who put them all in one. Each registration therefore receives the capped total in
    proportion to what it was assigned uncapped.

    The rule lives here rather than inside the query that usually feeds it, because it is
    also applied a date at a time when charting a course's progress (issue #2459), and one
    implementation of it is easier to keep honest than two.

    Args:
        rows: an iterable of (quest_id, max_xp, registration_id, xp_sum) tuples, one per
            pairing of a quest with a course registration the student put it against. max_xp of
            -1 means uncapped, and None means the quest has since been deleted, which is worth
            nothing.

    Returns:
        CappedXP: the capped XP by registration, and what it comes to altogether. The total is
        added up a whole quest at a time rather than from the per-registration shares, so it stays the
        exact number calculate_xp_to_date() reports instead of a sum of fractions.
    """
    rows = list(rows)

    # what each quest earned in total, to apply its cap before dividing it up
    quest_totals = {}
    for quest_id, _max_xp, _registration_id, xp_sum in rows:
        quest_totals[quest_id] = quest_totals.get(quest_id, 0) + xp_sum

    capped_totals = {}
    for quest_id, max_xp, _registration_id, _xp_sum in rows:
        if max_xp == -1:  # no limit
            capped_totals[quest_id] = quest_totals[quest_id]
        else:
            # max_xp is None when the quest was deleted
            capped_totals[quest_id] = min(quest_totals[quest_id], max_xp or 0)

    xp_by_registration = {}
    for quest_id, _max_xp, registration_id, xp_sum in rows:
        total = quest_totals[quest_id]
        share = capped_totals[quest_id] * xp_sum / total if total else 0
        xp_by_registration[registration_id] = xp_by_registration.get(registration_id, 0) + share

    return CappedXP(total=sum(capped_totals.values()), by_registration=xp_by_registration)


class CategoryManager(models.Manager):

    def all_published_with_importable_quests(self):
        """
        Returns a queryset of published campaigns (categories) in the library schema
        that have at least one importable quest: one that is published and not archived.

        Each returned campaign is annotated with:
        - quest_count: the number of importable quests in the campaign
        - xp_sum: the total XP across those importable quests

        This queryset is suitable for listing campaigns available for import
        or display in the shared library tab.
        """

        # Start with all categories filtered to only those marked published
        qs = self.get_queryset().filter(published=True)

        # Annotate with counts and sums of quests that are published and not archived.
        # Naming matches template fields for easier integration.

        # Note: These differ from the similarly named Category instance methods,
        # which run per object and query the local schema instead of the library schema.
        qs = qs.annotate(
            quest_count=Count(
                'quest',
                filter=Q(quest__published=True, quest__archived=False)
            ),
            xp_sum=Sum(
                'quest__xp',
                filter=Q(quest__published=True, quest__archived=False)
            )
        )

        # Exclude campaigns without any qualifying quests
        qs = qs.filter(quest_count__gt=0)

        # The aggregate annotation above groups the query, and Django emits no ORDER BY at all
        # for a grouped query, so Category.Meta.ordering is lost and the Library's campaigns
        # tab comes up in whatever order Postgres finds them. Ask for the title back (#2624).
        return qs.order_by('title')


class Category(IsAPrereqMixin, IsLibraryContentMixin, models.Model):
    """ Used to group quests into 'Campaigns'
    """
    title = models.CharField(max_length=50, unique=True)
    icon = models.ImageField(upload_to='icons/', null=True, blank=True)
    short_description = models.CharField(max_length=500, blank=True, null=True)
    published = models.BooleanField(
        default=True,
        help_text="Quests that are a part of an unpublished campaign won't appear on quest maps and won't be available to students."
    )

    import_id = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        help_text="This value links your campaign to the corresponding campaign within the Library."
        " Only change this value if you want to disconnect your campaign from the Library."
    )

    # Nothing reads this. Quest maps are laid out entirely by dagre, which places campaigns
    # where its own crossing-minimization puts them, and the campaign forms no longer offer
    # the field (#2675). It is kept rather than dropped because removing a column takes two
    # releases (CONTRIBUTING.md, "Migrations and the deploy window") and because it still
    # holds whatever ordering decks set, should map ordering be attempted again.
    map_order = models.PositiveIntegerField(
        default=0,
        help_text="Not currently used. Quest map layout is decided by the map's layout engine."
    )

    objects = CategoryManager()

    class Meta:
        verbose_name = "campaign"
        ordering = ["title"]

    def __str__(self):
        return self.title

    @property
    def title_with_status(self):
        """The campaign's title, followed by "(unpublished)" when the campaign isn't published.

        Used where staff pick or see a quest's campaign (the quest form's Campaign dropdown and the
        quest's own page), which list unpublished campaigns too, since a teacher builds a
        campaign's quests before publishing it (#2965). The mark says students can't see it yet.
        """
        if self.published:
            return self.title
        return f"{self.title} (unpublished)"

    def get_absolute_url(self):
        return reverse('quests:category_detail', kwargs={'pk': self.id})

    def get_icon_url(self):
        if self.icon and hasattr(self.icon, 'url'):
            return self.icon.url
        else:
            return SiteConfig.get().get_default_icon_url()

    def current_quests(self):
        """ Returns a queryset containing every currently available quest in this campaign."""
        return self.quest_set.all().published().not_archived()

    def quest_count(self):
        """ Returns the total number of quests available in this campaign.
        Views can provide quest_count_annotated (see CategoryList) to avoid a
        COUNT query per campaign per template access."""
        annotated = getattr(self, 'quest_count_annotated', None)
        if annotated is not None:
            return annotated
        return self.current_quests().count()

    def xp_sum(self):
        """ Returns the total XP available from completing all published quests in this campaign.
        Repeating quests are only counted once.
        Views can provide xp_sum_annotated (see CategoryList) to avoid an
        aggregate query per campaign."""
        if hasattr(self, 'xp_sum_annotated'):
            return self.xp_sum_annotated
        return self.current_quests().aggregate(Sum('xp'))['xp__sum']

    def condition_met_as_prerequisite(self, user, num_required=1):
        """
        The prerequisite is met if all quests in the campaign have been completed by the user
        param num_required: not used.
        """

        # get all the active quests in this campaign/category
        # active = not expired, past availability date and time, not archived, published (not draft)
        quests = self.quest_set.get_active()

        # get all approved submissions of these quests for this user
        submissions = QuestSubmission.objects.all_approved(user=user, active_semester_only=False).filter(quest__in=quests)

        # remove duplicates with distinct so only one submission per quest is counted
        # (there could be more than one submission if there are repeatable quests in the campaign)
        submissions = submissions.order_by('quest_id').distinct('quest')

        return quests.count() == submissions.count()

    def publish_with_quests(self):
        """
        Publish this campaign and all its associated non-archived quests atomically.

        This method sets the campaign's `published` field to True and updates all related quests
        to be published as well. The entire operation is wrapped in an atomic transaction to ensure
        data consistency: if any part of the update fails, all changes are rolled back so the
        campaign and quests are never left in a partially published state.

        This prevents scenarios where the campaign might be marked as published but some quests are not,
        or vice versa, maintaining integrity between the campaign and its quests.
        """
        with transaction.atomic():
            self.published = True
            self.full_clean()
            self.save(update_fields=['published'])
            for quest in self.quest_set.filter(archived=False, published=False):
                quest.published = True
                quest.full_clean()
                quest.save(update_fields=['published'])

    @staticmethod
    def autocomplete_search_fields():  # for grapelli prereq selection
        return ("title__icontains",)

    @staticmethod
    def gfk_search_fields():  # for AllowedGFKChoiceFiled
        return ["title__icontains"]

    @property
    def name(self):
        return self.title


class CommonData(models.Model):
    title = models.CharField(max_length=50, unique=True)
    instructions = models.TextField()
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.title


class XPItem(models.Model):
    """
    Abstract class to gather common data required of all XP granting models
    Need to get badges to use these...
    """
    name = models.CharField(max_length=50, unique=True)
    xp = models.PositiveIntegerField(default=0)
    xp_can_be_entered_by_students = models.BooleanField(
        default=False,
        help_text="Allow students to enter a custom XP value for their submission of this quest. The XP field above becomes the minimum value."
    )
    datetime_created = models.DateTimeField(auto_now_add=True, auto_now=False)
    datetime_last_edit = models.DateTimeField(auto_now_add=False, auto_now=True)
    short_description = models.CharField(max_length=500, blank=True, null=True)
    published = models.BooleanField(
        default=True,
        help_text="If not checked, this quest will not be published and will appear in your Drafts tab."
    )
    archived = models.BooleanField(
        default=False,
        # TODO: Update help_text once archiving also affects prerequisites, submissions, or other quest behavior.
        help_text="Move this quest into the Archived tab."
    )
    sort_order = models.IntegerField(default=0)
    max_repeats = models.IntegerField(default=0, help_text='0 = not repeatable; -1 = unlimited repeats')
    max_xp = models.IntegerField(
        default=-1,
        help_text="The maximum amount of XP that can be gain by repeating this quest. If the Max Repeats hasn't been hit yet \
        then quest will continue to appear after this number is reached, but students will no longer \
        gain XP for completing it; -1 = unlimited"
    )
    repeat_per_semester = models.BooleanField(
        default=False,
        help_text='Repeatable once per semester, and Max Repeats becomes additional repeats per semester'
    )
    hours_between_repeats = models.PositiveIntegerField(default=0)
    date_available = models.DateField(default=timezone.localdate)  # timezone aware!
    time_available = models.TimeField(default=datetime.time.min)  # midnight local time
    date_expired = models.DateField(blank=True, null=True,
                                    help_text='If both Date and Time expired are blank, then the quest never expires')
    time_expired = models.TimeField(blank=True, null=True,  # local time
                                    help_text='If Date expired is blank, expire at this time every day \
                                    and reappear at midnight. If this is blank, then midnight assumed.')
    icon = models.ImageField(upload_to='icons/', blank=True, null=True)  # needs Pillow for ImageField

    class Meta:
        abstract = True
        # manual ordering of a quest queryset places quests with smaller sort_order values above larger ones by default
        # as such, the original value for sort_order (-sort_order,) orders quests upside-down
        # the sort_order value in this list should be reverted to -sort_order once manually sorting is not necessary
        # further information can be found here: https://github.com/bytedeck/bytedeck/pull/1179
        ordering = ["sort_order", "date_expired", "time_expired", "name"]

    def __str__(self):
        return self.name

    # allow us to handle iconless items.  Use with: <img src="{{ object.icon|default_if_none:'#' }}" />
    def icon_url(self):
        if self.icon and hasattr(self.icon, 'url'):
            return self.icon.url

    def get_absolute_url(self):
        return reverse('quests:quest_detail', kwargs={'quest_id': self.id})

        # def get_icon_url(self):
        #     return "/images/s.jpg"

    @property  # requiredfor prerequisite checking
    def active(self):
        """
        Available as a property to make compatible with Badge.published attribute
        :return: True if should appear to students (need to still check prereqs and previous submissions)
        """
        # Active means there is no reason to keep it from every student. Only the first reason is
        # worked out, so this stops at the first setting that closes the item, and it can never
        # disagree with the reasons a teacher is shown (#2966).
        return next(self.iter_unavailable_reasons(), None) is None

    def iter_unavailable_reasons(self):
        """Yield each reason this item is closed to every student, as a sentence for a teacher.

        These are the item's own settings, which close it to everyone; a student's prerequisites,
        submissions and course are checked separately by ``is_available``. ``active`` is True when
        this yields nothing, and ``unavailable_reasons`` lists everything it yields.

        Yields:
            str: one sentence per reason, such as "It's archived.".
        """
        if self.archived:
            yield "It's archived."

        if not self.published:
            yield "It's a draft: Published isn't ticked on its form."

        campaign = getattr(self, 'campaign', None)
        if campaign and not campaign.published:
            yield f"Its campaign, {campaign.title}, isn't published."

        if self.expired():
            yield self.expired_reason()

        # Closed until its available date, and on that date until its available time.
        now = timezone.localtime()
        if self.date_available > now.date() or (self.date_available == now.date() and self.time_available > now.time()):
            yield f"It doesn't open until {time_format(self.time_available)} on {date_format(self.date_available)}."

    def unavailable_reasons(self):
        """Every reason this item is closed to every student, for the banner a teacher sees on its
        page (#2966). Empty when students can get it, subject to their own prerequisites.

        Returns:
            list[str]: the sentences ``iter_unavailable_reasons`` yields, in its order.
        """
        return list(self.iter_unavailable_reasons())

    def expired_reason(self):
        """Say when an expired item expired, following the rules ``QuestQuerySet.not_expired`` applies.

        Returns:
            str: the sentence, for an item whose ``expired()`` is True.
        """
        if self.date_expired and self.time_expired:
            return f"It expired at {time_format(self.time_expired)} on {date_format(self.date_expired)}."
        if self.date_expired:
            return f"It expired at the end of {date_format(self.date_expired)}."
        # With no date, it expires at its time every day and comes back at midnight.
        return f"It closes at {time_format(self.time_expired)} every day, and opens again at midnight."

    def is_available(self, user, blocking=True):
        """This quest should be in the user's available tab.  Doesn't check exactly, but same criteria.
        Should probably put criteria in one spot and share.  See QuestManager.get_available()

        Args:
            user (User): the student to answer for.
            blocking (bool): whether a blocking quest holding this student's quests back counts
                against this one, matching the parameter of the same name on
                ``QuestManager.get_available``. False answers as if nothing were blocking, which
                is what tells a quest held back by another one apart from a quest whose own
                prerequisites are not met.

        Returns:
            bool: whether the student can start this quest now.
        """

        available = (
            self.active
            and QuestSubmission.objects.not_submitted_or_inprogress(user, self)
            and Prereq.objects.all_conditions_met(self, user)
        )

        if available and not user.profile.has_current_course:
            return self.available_outside_course

        if available and blocking:
            return not self.blocked_by(user).exists()

        return available

    def blocked_by(self, user):
        """The blocking quests holding this quest back for this student, if any.

        A quest marked ``blocking`` holds every other quest back while it is available to the
        student or while they have it in progress, which ``QuestQuerySet.block_if_needed`` applies
        by reducing the Available tab to blocking quests. Starting a quest is a different code
        path, and this is what makes it answer the same way, so that a quest kept out of the tab
        is not still handed out by the quest map or its own url (#2729).

        Blocking quests do not hold each other back, and staff see every published quest in their
        tab whatever is blocking, so neither is held back here.

        Args:
            user (User): the student to answer for.

        Returns:
            QuestQuerySet: the blocking quests responsible, empty when nothing holds this back.
        """
        if self.blocking or user.is_staff:
            return Quest.objects.none()
        return Quest.objects.get_blocking_quests(user)

    def is_repeatable(self):
        return self.max_repeats != 0


class QuestQuerySet(models.QuerySet):

    def exclude_hidden(self, user):
        """ Users can "hide" quests.  This is stored in their profile as a list of quest ids """
        return self.exclude(pk__in=user.profile.get_hidden_quests_as_list())

    def block_if_needed(self, user=None):
        """ If there are blocking quests or blocking subs in progress, only return blocking quests.
        Otherwise, return full qs """
        blocking_quests = self.filter(blocking=True)
        if user:
            # Check the student's submissions in progress.
            blocking_subs_in_progress = QuestSubmission.objects.all_not_completed(user=user, blocking=False).filter(quest__blocking=True)  # noqa
        else:
            blocking_subs_in_progress = False

        if blocking_quests or blocking_subs_in_progress:
            return blocking_quests
        else:
            return self

    def datetime_available(self):
        now_local = timezone.now().astimezone(timezone.get_default_timezone())

        # Filter quests with available date on or before today
        qs = self.filter(date_available__lte=now_local.date())

        # Exclude quests that become available today but haven't reached the time
        return qs.exclude(Q(date_available=now_local.date()) & Q(time_available__gt=now_local.time()))

    def not_expired(self):
        """
        If date_expired and time_expired are null: quest never expires
        If date_expired exists, but time_expired is null: quest expires after the date (midnight)
        If date_expired and time_expired exist: thing expires on that date, after the time
        If only time_expired exists: thing expires after the time, daily
            (so would become not expired again at midnight when time = 00:00:00)
        :return:
        """
        now_local = timezone.localtime()

        # Filter for quests that have EITHER no expiry date, OR an expiry date that is after today
        qs_date = self.filter(Q(date_expired=None) | Q(date_expired__gte=now_local.date()))

        # Remove quests that have the current date AND past expiry time
        qs_date = qs_date.exclude(Q(date_expired=now_local.date()) & Q(time_expired__lt=now_local.time()))

        # Remove quests with no expiry date AND past expiry time (i.e. daily expiration at set time)
        return qs_date.exclude(Q(date_expired=None) & Q(time_expired__lt=now_local.time()))

    def with_is_expired(self):
        """Annotate each quest with ``is_expired``, so a page can read it without a query each.

        ``Quest.expired()`` reads this annotation when it is present, and falls back to a query
        per quest when it is not, which a list of thirty pays thirty times over. The value comes
        from ``not_expired()`` rather than from a second copy of the date and time rules, so the
        two can never disagree about what expired means.

        Returns:
            QuerySet[Quest]: the same quests, each carrying a boolean ``is_expired``.
        """
        # Archived quests are looked up too: expiry depends only on the dates and times, and
        # the manager's default queryset leaves archived quests out (#2973).
        not_expired = self.model.objects.all_including_archived().filter(id=OuterRef("id")).not_expired().values("id")

        return self.annotate(
            is_expired=ExpressionWrapper(~Exists(not_expired), output_field=BooleanField()),
        )

    def published(self):
        """
        Returns a queryset containing only quests that are published.
        """
        return self.filter(published=True)

    def active_or_no_campaign(self):
        """With self as an argument, returns a filtered queryset
        containing only quests in published campaigns or quests without campaigns.
        """
        return self.exclude(campaign__published=False)

    def not_archived(self):
        return self.exclude(archived=True)

    def available_without_course(self):
        return self.filter(available_outside_course=True)

    # TODO: this should be generic and placed in the prerequisites app
    # extend models.Model (e.g. PrereqModel) and prereq users should subclass it
    def get_conditions_met(self, user):
        """
        Takes a queryset and returns a subset of items which have had their prerequisite conditions met
        by the user
        :param user:
        :return: A queryset of the prerequisite's that have been met so far
        """
        pk_met_list = self.get_pk_met_list(user) or [0]
        return self.filter(pk__in=pk_met_list)

    def not_in_progress_completed_or_cooldown(self, user):
        """filter the queryset to remove quests that are:
          1. already inprogress for the user (is_completed=False)
          2. completed and not repeatable (is_completed=True and max_repeats=0 and repeatable_per_semester=False )
          3. completed, repeatable but still in hourly (max_repeats>0 and now - first_time_completed > hours_between_repeats)
          4. completed and repeatable and max repeats reached this semester
          5. completed and repeatable and max all time repeats reached (for repeatable_per_semester=False)

          These need to be grouped together, so that we can start with a queryset that removes all inprogress submissions first
          and don't have to worry about them when considering repeats, which are more complicated.

        Condition 4 is a per-semester cap, so it counts only what the student completed in the
        semester they are in now (``semester_for(user)``); condition 5 is an all-time cap and
        counts every submission. Quest.is_repeat_available() answers the same question one quest
        at a time, for the quest page, so the two have to agree.

        Args:
            user: the student whose submissions decide what is left, and whose semester the
                per-semester cap is measured in.

        Returns:
            QuestQuerySet: the quests still open to them, with the five cases above removed.
        """

        # Condition 1: remove inprogress submissions
        # remember qs is a queryset of Quest objects, not QuestSubmission objects.
        qs = self.not_in_progress(user)

        # This is completed submissions and quests ALL TIME, not just current semester
        completed_subs_all_time = QuestSubmission.objects.all_completed(user=user, active_semester_only=False)
        completed_quests_all_time = qs.filter(pk__in=completed_subs_all_time.values_list('quest__id', flat=True))

        # This is completed submissions THIS SEMESTER ONLY
        completed_subs_current = QuestSubmission.objects.all_completed(user=user)
        completed_quests_current = qs.filter(pk__in=completed_subs_current.values_list('quest__id', flat=True))

        # Condition 2: remove completed submissions that are not repeatable
        subs_to_exclude_2 = completed_subs_all_time.filter(Q(quest__max_repeats=0) & Q(quest__repeat_per_semester=False))
        quests_to_exclude = subs_to_exclude_2.values_list('quest__id', flat=True)

        qs = qs.exclude(pk__in=quests_to_exclude)

        # Condition 3: remove completed submissions that are repeatable, but still in cooldown

        # Calculate the cooldown expression based on hours_between_repeats
        current_time = timezone.now()
        cooldown_time = ExpressionWrapper(
            current_time - F('hours_between_repeats') * timezone.timedelta(hours=1),
            output_field=DateTimeField()
        )

        # start with completed subs this semester (already filtered our non-repeatable)
        # annotate the latest `first_time_completed` for submissions of this quest
        # so we can use that time to determine if cooldown is complete
        cooldown_quests = completed_quests_current.annotate(
            latest_submission_time=Max(
                'questsubmission__first_time_completed',
                filter=Q(questsubmission__user_id=user.id)
            )
        )
        # Quests in cooldown will have latest_submission_time > now - hours_between_repeats
        # (cooldown_time = now - hours_between_repeats)
        cooldown_quests = cooldown_quests.filter(latest_submission_time__gt=cooldown_time)

        qs = qs.exclude(pk__in=cooldown_quests)

        # CONDITION 4: remove completed and repeatable and max repeats reached this semester
        #
        # Counting only what the student completed in the semester they are in now, which is what
        # makes this a per-semester cap. A repeat_per_semester quest gives them max_repeats goes
        # every semester, so the goes they used in an earlier one must not come off this
        # semester's allowance: counting all of them hides the quest from a student who has
        # barely started it this term (#2714).
        from courses.models import semester_for

        completed_this_semester = Q(
            questsubmission__user_id=user.id,
            questsubmission__is_completed=True,
            questsubmission__semester=semester_for(user),
        )
        max_repeats_this_sem = completed_quests_current.annotate(
            submission_count=Count('questsubmission', filter=completed_this_semester)
        )
        # need to account for max_repeats=-1 (unlimited repeats), don't remove those
        max_repeats_this_sem = max_repeats_this_sem.filter(~Q(max_repeats=-1) & Q(submission_count__gt=F('max_repeats')))

        qs = qs.exclude(pk__in=max_repeats_this_sem)

        # CONDITION 5: remove completed and repeatable and max all-time repeats reached (for repeatable_per_semester=False)
        max_repeats_all_time = completed_quests_all_time.filter(repeat_per_semester=False).annotate(
            submission_count=Count(
                'questsubmission',
                filter=Q(questsubmission__user_id=user.id)
            )
        )
        # need to account for max_repeats=-1 (unlimited repeats), don't remove those
        max_repeats_all_time = max_repeats_all_time.filter(~Q(max_repeats=-1) & Q(submission_count__gt=F('max_repeats')))

        qs = qs.exclude(pk__in=max_repeats_all_time)

        return qs

    def not_in_progress(self, user):
        """
        Exclude all quests where the user has a submission in progress,
        """
        in_progress_subs = QuestSubmission.objects.all_not_completed(user=user, active_semester_only=False)
        return self.exclude(pk__in=in_progress_subs.values_list('quest__id', flat=True))

    def editable(self, user):
        if user.is_staff:
            return self
        else:
            return self.filter(editor=user.id)

    def get_pk_met_list(self, user):
        model_name = f'{Quest._meta.app_label}.{Quest._meta.model_name}'
        pk_met_list = PrereqAllConditionsMet.objects.filter(user=user, model_name=model_name).first()
        if not pk_met_list:
            from prerequisites.tasks import update_quest_conditions_for_user
            pk_met_list = update_quest_conditions_for_user(user.id)
            pk_met_list = PrereqAllConditionsMet.objects.get(id=pk_met_list)
        return json.loads(pk_met_list.ids)


class QuestManager(models.Manager):
    def get_queryset(self, include_archived=False):
        """
        Return a QuestQuerySet for this manager.

        Args:
            include_archived (bool): If False (default), exclude archived quests from the queryset.
                                    If True, include archived (all quests would be in the queryset).

        Returns:
            QuestQuerySet: The queryset, filtered according to the include_archived flag.
        """
        qs = QuestQuerySet(self.model, using=self._db)
        if not include_archived:
            qs = qs.not_archived()
        return qs

    def get_active(self):
        """
        Return all active quests

        Returns:
            QuestQuerySet: a queryset, which includes quests with an available date on or before the given day,
                           excludes expired quests, and those that aren't published.
                           Finally filtered to include quests with an active campaign or no campaign.
        """
        return self.get_queryset().datetime_available().not_expired().published().active_or_no_campaign()

    def all_including_archived(self):
        """
        Return a QuestQuerySet of all quests including archived.

        This calls `get_queryset` with `include_archived=True` to include archived quests.

        Returns:
            QuestQuerySet: The queryset including all quests regardless of archived status.
        """
        return self.get_queryset(include_archived=True)

    def get_available(self, user, remove_hidden=True, blocking=True):
        """ Quests that should appear in the user's Available quests tab.   Should exclude:
        1. Quests whose available date & time has not past, or quest that have expired
        2. Quests that are not published or archived
        3. Quests that are a part of an inactive campaign
        4. Quests whose prerequisites have not been met
        5. Quests that are not currently submitted for approval or already in progress
        6. Quests whose maximum repeats have been completed (including repeat_per_semester)
        7. Quests whose repeat time has not passed since last completion
        8. Check for blocking quests (available and in-progress), if present, remove all others

        Args:
            user (User): the student to answer for.
            remove_hidden (bool): whether to drop the quests the student has hidden.
            blocking (bool): whether to apply 8. False keeps the quests a blocking quest would
                otherwise crowd out, which is how ``get_blocking_quests`` reads the quests that
                are doing the blocking without the rule hiding its own inputs.

        Returns:
            QuestQuerySet: the quests for the student's Available tab.
        """
        qs = self.get_active().select_related('campaign')  # exclusions 1, 2 & 3
        qs = qs.get_conditions_met(user)  # 4
        available_quests = qs.not_in_progress_completed_or_cooldown(user)  # 5, 6 & 7

        if blocking:
            available_quests = available_quests.block_if_needed(user=user)  # 8
        if remove_hidden:
            available_quests = available_quests.exclude_hidden(user)
        return available_quests

    def get_blocking_quests(self, user):
        """The blocking quests holding this student's other quests back, if there are any.

        A quest marked ``blocking`` stops every other quest while it is available to the student
        or while they have it in progress. Both places that decide what a student can do read it
        from here, so that they agree: ``QuestQuerySet.block_if_needed`` reduces the Available tab
        to blocking quests, and ``XPItem.is_available`` refuses to start the rest (#2729). Having
        the quests themselves, rather than a yes or no, is what lets both say which quest is
        responsible.

        Quests the student has hidden count. Hiding a quest takes it out of the tab but not out of
        the way, so a student who hides a blocking quest still has to finish it, and still needs
        to be told which quest that is.

        An archived or unpublished quest is out of the way even to a student still holding it in
        progress, because ``all_not_completed`` drops its submission. ``block_if_needed`` reads
        that same call for the tab, so counting one here would put a quest back in the tab that
        its own page then refused.

        Args:
            user (User): the student to answer for.

        Returns:
            QuestQuerySet: the blocking quests in play, empty when nothing is being held back.
        """
        available = self.get_available(user, remove_hidden=False, blocking=False).filter(blocking=True)
        in_progress = QuestSubmission.objects.all_not_completed(user).filter(quest__blocking=True)
        return self.get_queryset().filter(
            Q(pk__in=available.values_list('pk', flat=True))
            | Q(pk__in=in_progress.values_list('quest_id', flat=True))
        )

    def get_available_without_course(self, user):
        qs = self.get_active().get_conditions_met(user).available_without_course()
        return qs.not_in_progress_completed_or_cooldown(user)

    def get_in_cooldown(self, user):
        """Repeatable quests the user completed this semester that are still within cooldown (issue #57).

        These would be available to repeat except that their per-quest cooldown
        (``hours_between_repeats``) hasn't elapsed since the last completion, so the Available tab
        shows them as "available again soon" (with a countdown) instead of letting them be started.
        Quests already at their repeat cap are excluded — they won't come back. Uses the same active /
        prerequisite / not-in-progress / not-hidden filters as ``get_available`` so the two lists are
        consistent and disjoint (``get_available`` excludes exactly these via its cooldown condition).
        """
        now = timezone.now()
        qs = self.get_active().select_related('campaign').get_conditions_met(user).not_in_progress(user)
        completed_quest_ids = QuestSubmission.objects.all_completed(user=user).values_list('quest_id', flat=True)
        qs = qs.filter(pk__in=completed_quest_ids).exclude_hidden(user)

        cooldown_ids = []
        for quest in qs:
            next_available = quest.next_repeat_available(user)
            if next_available is not None and next_available > now:
                cooldown_ids.append(quest.pk)
        return qs.filter(pk__in=cooldown_ids)

    def all_drafts(self, user):
        """
        Return a queryset of draft quests (not published)
        for staff and allowed TAs only.

        Args:
            user: The user requesting quests from the Drafts tab

            Returns:
                QuerySet of draft quests if the user is staff or a TA with editable draft quests, empty otherwise.
        """
        # These quests render the same template rows as the staff "available"
        # tab, which reads each quest's campaign, editor profile and tags, so
        # prefetch them here too (the available queryset already does).
        qs = self.get_queryset().filter(published=False).select_related(
            "campaign", "editor__profile"
        ).prefetch_related("tags")

        if user.is_staff:
            return qs
        else:  # TA
            return qs.editable(user)

    def all_archived(self, user):
        """
        Return a queryset of archived quests for staff users only.

        Args:
            user: The user requesting archived quests

        Returns:
            QuerySet of archived quests if user is staff, empty list otherwise
        """
        if user.is_staff:
            # Same template as the "available" tab (see all_drafts), so
            # prefetch campaign, editor profile and tags to avoid per-row queries.
            qs = self.get_queryset(include_archived=True).filter(archived=True).select_related(
                "campaign", "editor__profile"
            ).prefetch_related("tags")
            return qs
        return self.get_queryset().none()


class Quest(IsAPrereqMixin, IsLibraryContentMixin, HasPrereqsMixin, TagsModelMixin, XPItem):
    """
    A model representing a Quest.

    A Quest in this context is an assignment or task that the student must complete.
    It contains several options for controlling how and when the quest is published and completed.

    IsAPrereqMixin: Requires that the condition_met_as_prerequisite method be implemented,
                    allowing this to function as a prerequisite to other quests.
    HasPrereqsMixin: provides functionalities related to having prerequisites.
    TagsModelMixin: provides tagging functionalities.
    XPItem: A quest grants XP to the user when completed. This mixin provides the XP related functionalities.
    """
    verification_required = models.BooleanField(default=True,
                                                help_text="Teacher must approve submissions of this quest.  If \
                                                unchecked then submissions will automatically be approved and XP \
                                                granted without the teacher seeing the submission.")
    hideable = models.BooleanField(default=True, help_text="Students can choose to hide this quest from their list of \
                                                 available quests. ")
    available_outside_course = models.BooleanField(default=False,
                                                   help_text="Allows student to view and submit this quest without "
                                                             "having joined a course.  E.g. for quests you might "
                                                             "still want available to past students.")
    # db_default as well as default: during a deploy the outgoing version still inserts quests
    # without this column, so the database has to fill it in (CONTRIBUTING.md, "Migrations and the
    # deploy window").
    competency_self_assessment = models.BooleanField(
        default=False, db_default=False, verbose_name="Ask for a self-assessment",
        help_text="When handing in this quest, students may choose the level they think their work shows in "
                  "each of its competencies. You see their self-assessment beside your own levels; it never "
                  "counts toward their current level.",
    )
    # categories = models.ManyToManyField(Category, blank=True)
    specific_teacher_to_notify = models.ForeignKey(
        settings.AUTH_USER_MODEL, limit_choices_to={'is_staff': True}, blank=True, null=True,
        help_text="Notifications related to this quest will be sent to this teacher "
                  "even if they do not teach the student.",
        on_delete=models.SET_NULL
    )
    campaign = models.ForeignKey(Category, blank=True, null=True, on_delete=models.SET_NULL)
    common_data = models.ForeignKey(CommonData, blank=True, null=True, on_delete=models.SET_NULL)
    instructions = models.TextField(blank=True, verbose_name='Quest Details')
    submission_details = models.TextField(blank=True, verbose_name='Submission Instructions')
    instructor_notes = models.TextField(blank=True, null=True,
                                        help_text="This field is only visible to Staff. \
                                        Use it to place answer keys or other notes.")

    quick_reply = models.CharField(
        blank=True, max_length=255, default="",
        verbose_name="Quick Reply Text",
        help_text="Quest-specific text (e.g. a reminder for a common mistake) that you can insert "
                  "into a reply with one button when approving or returning submissions of this quest."
    )

    editor = models.ForeignKey(settings.AUTH_USER_MODEL, blank=True, null=True, related_name="quest_editor",
                               help_text='Provides a student TA access to work on the draft of this quest.',
                               on_delete=models.SET_NULL)

    import_id = models.UUIDField(blank=True, null=True, default=uuid.uuid4, unique=True,
                                 help_text="Only edit this if you want to link to a quest in another system so that "
                                           "when importing from that other system, it will update this quest. "
                                           "Otherwise do not edit this or it will break existing links!")

    blocking = models.BooleanField(default=False,
                                   help_text="When this quest becomes available, it will block all other "
                                             "non-blocking quests until this one is submitted.")

    map_transition = models.BooleanField(
        default=False,
        help_text='Break maps at this quest. This quest will link to a new map.'
    )

    # What does this do to help us?
    prereq_parent = GenericRelation(Prereq,
                                    content_type_field='parent_content_type',
                                    object_id_field='parent_object_id')

    prereq_prereq = GenericRelation(Prereq,
                                    content_type_field='prereq_content_type',
                                    object_id_field='prereq_object_id')

    prereq_or_prereq = GenericRelation(Prereq,
                                       content_type_field='or_prereq_content_type',
                                       object_id_field='or_prereq_object_id')

    objects = QuestManager()

    # Python by default doesn't inherit inner classes. In this case, the default ordering provided in XPItem.Meta is
    # not inherited, therefore we are doing it here.
    class Meta(XPItem.Meta):
        pass

    @classmethod
    def get_model_name(cls):
        return f'{cls._meta.app_label}.{cls._meta.model_name}'

    def get_icon_url(self):
        if self.icon and hasattr(self.icon, 'url'):
            return self.icon.url
        elif self.campaign and self.campaign.icon and hasattr(self.campaign.icon, 'url'):
            return self.campaign.icon.url
        else:
            return SiteConfig.get().get_default_icon_url()

    def is_repeat_available(self, user):
        "Assumes one submission has already been completed"
        latest_sub = QuestSubmission.objects.all_for_user_quest(user, self, False).latest('first_time_completed')
        time_of_last = latest_sub.first_time_completed

        # happens if submission hasn't been completed yet. i.e. still in progress.
        if not time_of_last:
            return False

        # if haven't maxed out repeats
        if self.repeat_per_semester:
            # get all completed this semester
            qs = QuestSubmission.objects.all_completed(user=user).filter(quest=self)
            if qs.count() > self.max_repeats:
                return False
        elif latest_sub.ordinal > self.max_repeats and self.max_repeats != -1:
            return False

        # Haven't maxed out yet, so check times
        time_since_last = timezone.now() - time_of_last
        hours_since_last = time_since_last.total_seconds() // 3600
        # and the proper amount of time has passed
        if hours_since_last >= self.hours_between_repeats:
            return True
        else:
            return False

    def next_repeat_available(self, user):
        """When this repeatable quest will next be available to `user` to repeat, or None (issue #57).

        Returns a datetime — the last completion time plus ``hours_between_repeats`` — when the user
        has completed this repeatable quest but has not yet reached its repeat cap. Returns None when
        the quest is not repeatable, has never been completed by the user, or has already reached its
        repeat cap (so it will not become available again). The datetime may be in the past if the
        cooldown has already elapsed (i.e. the quest is available to repeat right now). Mirrors the
        cap/timing logic of ``is_repeat_available``.
        """
        if self.max_repeats == 0 and not self.repeat_per_semester:
            return None  # not repeatable

        submissions = QuestSubmission.objects.all_for_user_quest(user, self, False)
        if not submissions.exists():
            return None

        latest_sub = submissions.latest('first_time_completed')
        if not latest_sub.first_time_completed:
            return None  # the latest attempt is still in progress, not completed

        # already at the repeat cap → it won't come back
        if self.repeat_per_semester:
            if QuestSubmission.objects.all_completed(user=user).filter(quest=self).count() > self.max_repeats:
                return None
        elif self.max_repeats != -1 and latest_sub.ordinal > self.max_repeats:
            return None

        return latest_sub.first_time_completed + timezone.timedelta(hours=self.hours_between_repeats)

    def condition_met_as_prerequisite(self, user, num_required=1):
        """
        Defines how this model's requirements are met as a prerequisite to other models
        :param user:
        :param num_required:
        :return: True if the condition have been met for this object.
        """
        num_approved = QuestSubmission.objects.all_for_user_quest(user, self, False).approved().count()
        # print("num_approved: " + str(num_approved) + "/" + str(num_required))
        return num_approved >= num_required

    def is_editable(self, user):
        if user.is_staff:
            return True
        else:
            return user == self.editor and not self.published

    def expired(self):
        """Returns True if the quest has expired, False otherwise.
        See QuestQueryset.expired() for details.
        """
        # If the queryset annotated ``is_expired`` (as the quest list and campaign
        # detail views do), reuse it instead of issuing a query. Templates call
        # this for every quest in a list, so per-row queries add up quickly.
        if hasattr(self, "is_expired"):
            return self.is_expired
        # utilize existing code in QuestQuerySet method not_expired(), looking among archived
        # quests too, since archiving a quest doesn't change whether it has expired (#2973)
        return not Quest.objects.all_including_archived().filter(id=self.id).not_expired().exists()


# QuestSubmission ###############################################

class QuestSubmissionQuerySet(models.query.QuerySet):
    def get_user(self, user):
        return self.filter(user=user)

    def block_if_needed(self):
        """ If there are blocking quests, only return them.  Otherwise, return full qs """
        subs_with_blocking_quests = self.filter(quest__blocking=True)
        if subs_with_blocking_quests:
            return subs_with_blocking_quests
        else:
            return self

    def get_quest(self, quest):
        return self.filter(quest=quest)

    def approved(self):
        return self.filter(is_approved=True).order_by('-time_approved')

    def not_approved(self):
        return self.filter(is_approved=False)

    def completed(self, oldest_first=False):
        if oldest_first:
            return self.filter(is_completed=True)
        else:
            return self.filter(is_completed=True).order_by('-time_completed')

    def not_completed(self):
        return self.filter(is_completed=False).order_by('-time_completed')

    def has_completion_date(self):
        return self.filter(time_completed__isnull=False)

    def grant_xp(self):
        """Filter the queryset of submissions to only include those that are not skipped, i.e. filter for do_not_grant_xp=False."""
        return self.filter(do_not_grant_xp=False)

    def get_semester(self, semester):
        """Submissions made in `semester`.

        None is a semester's worth of work in its own right rather than a missing filter
        (issue #2413): a student between terms, and staff who never register, are in no
        semester, so what they hand in is stamped with none. Reading those rows back is the
        only way the student who made them can see them.

        Args:
            semester: a Semester or its id, or None for the work that belongs to no semester.

        Returns:
            QuestSubmissionQuerySet: the submissions in that semester, or the unstamped ones
            when there is no semester.
        """
        return self.filter(semester=semester)

    def in_open_or_no_semester(self):
        """Submissions no finished term owns: what a deck-wide staff view of current work holds.

        Every open semester's work, since a deck can run several at once (issue #2157 Phase
        3, #1781) and scoping to the deck's default would hide everything the other cohort
        hands in. Plus the work stamped with no semester at all (issue #2413), which is what
        someone registered in none hands in: a student between terms doing a quest marked
        available outside a course, or staff trying one out. That work reaches no teacher's
        own queue, since the queue is built from a registration and they hold none, so the
        deck-wide view is the only place it can be approved from.

        Returns:
            QuestSubmissionQuerySet: the submissions in an open semester or in none.
        """
        from courses.models import Semester  # locally, since courses imports this module

        return self.filter(Q(semester__status=Semester.Status.OPEN) | Q(semester__isnull=True))

    def get_not_semester(self, semester):
        """Submissions made outside `semester`.

        Args:
            semester: a Semester or its id, or None for the work that belongs to no semester.

        Returns:
            QuestSubmissionQuerySet: the submissions from any other semester. For None that
            is every stamped submission: someone in no semester has all their past terms
            behind them, and the unstamped work is what they are doing now.
        """
        return self.exclude(semester=semester)

    def get_completed_before(self, date):
        return self.filter(time_approved__lte=date)

    def for_teacher_only(self, teacher):
        """The submissions one teacher is responsible for, as their approval queues show them.

        A submission is theirs on either of two counts: the student who made it is in a group
        this teacher currently teaches, or the quest itself names this teacher to notify
        whoever hands it in.

        "Currently teaches" is read from the student's own registration rather than from the
        deck's default semester, since a deck can run several semesters at once (issue #2157
        Phase 3): scoping it to the default would empty the queue of a teacher whose group
        runs in the other one. The registration has to be the one that produced the submission
        (its semester matches the submission's), so a teacher only ever sees the work of the
        term they teach that student in. With no semester open nobody has a current teacher,
        leaving only the quests this teacher asked to be notified about.

        Args:
            teacher (User): the teacher whose queue this is. None means a deck-wide view of
                every teacher's submissions, so the queryset comes back unfiltered.

        Returns:
            QuestSubmissionQuerySet: the submissions belonging to this teacher, without
            duplicates when a student holds several registrations that match.
        """
        from courses.models import Semester  # locally, since courses imports this module

        if teacher is None:
            return self
        else:
            # all three conditions sit in one Q so they match a single registration, rather
            # than pairing any open-semester registration with any block this teacher teaches
            teacher_filter = Q(quest__specific_teacher_to_notify=teacher) | Q(
                user__coursestudent__semester__status=Semester.Status.OPEN,
                user__coursestudent__semester=F('semester'),
                user__coursestudent__block__current_teacher=teacher,
            )
            return self.filter(teacher_filter).distinct()

    def exclude_archived_quests(self):
        return self.exclude(quest__archived=True)

    def exclude_quests_not_published(self):
        return self.exclude(quest__published=False)


class QuestSubmissionManager(models.Manager):
    def get_queryset(self,
                     active_semester_only=False,
                     exclude_archived_quests=True,
                     exclude_quests_not_published=True,
                     include_related=True,
                     user=None):
        """Submissions, optionally limited to the semester being earned in right now.

        Args:
            active_semester_only (bool): limit to the current semester's submissions.
            exclude_archived_quests (bool): drop submissions of archived quests.
            exclude_quests_not_published (bool): drop submissions of draft quests.
            include_related (bool): join the related objects the templates almost always need.
            user (User): whose semester to limit to. Their registration names it (issue #2157
                Phase 3), and someone holding none is in no semester, so their work is the
                work stamped with none. Without a user this is a deck-wide staff view, which
                covers every open semester and the unstamped work besides: a deck can run two
                cohorts on different calendars, and a teacher's queues have to hold both
                cohorts' work rather than one semester's.

        Returns:
            QuestSubmissionQuerySet: the matching submissions.
        """
        from courses.models import semester_for  # locally, since courses imports this module

        qs = QuestSubmissionQuerySet(self.model, using=self._db)
        if active_semester_only:
            qs = qs.get_semester(semester_for(user)) if user is not None else qs.in_open_or_no_semester()
        if exclude_archived_quests:
            qs = qs.exclude_archived_quests()
        if exclude_quests_not_published:
            qs = qs.exclude_quests_not_published()

        # Add effiencies by getting additional related objects we'll almost always need
        if include_related:
            qs = qs.select_related('quest', 'quest__campaign', 'user__profile')
            qs = qs.prefetch_related('quest__tags')

        return qs

    def flagged(self, user):
        return self.get_queryset().filter(flagged_by=user)

    def all_approved(self, user=None, quest=None, up_to_date=None, active_semester_only=True, teacher=None):
        """
        Return a queryset of all approved submissions within the provided parameters.

        If user is None, then this is a staff member's view of all approved submissions.
        If quest is provided, then this is a staff member's view of all approved submissions for that quest.
        If teacher is provided, only the submissions that teacher is responsible for (see
        for_teacher_only), as the Approved tab lists them for a teacher's own groups (#2672).

        Args:
            user (User): whose approved submissions to return, or None for every student's.
            quest (Quest): the quest to narrow to, or None for every quest.
            up_to_date (datetime): the latest approval time to include (inclusive), or None for no cutoff.
            active_semester_only (bool): whether to keep only the active semester's submissions.
            teacher (User): the teacher whose submissions to narrow to, or None for every
                teacher's. As for_teacher_only draws it, that is the work of the students in
                their groups plus any submission of a quest that names them to be notified,
                whoever made it. It narrows whether or not a user is given.

        Returns:
            QuestSubmissionQuerySet: the approved submissions.
        """
        qs = self.get_queryset(active_semester_only,
                               exclude_quests_not_published=False,
                               user=user,
                               ).approved()

        if user:
            qs = qs.get_user(user)

        if quest is not None:
            qs = qs.get_quest(quest)

        if up_to_date is not None:
            qs = qs.get_completed_before(up_to_date)

        return qs.for_teacher_only(teacher)

    # i.e In Progress
    def all_not_completed(self, user=None, active_semester_only=True, blocking=False):
        """ Returns a queryset of all QuestSubmissions that are currently in progress.
        This could be quests a student has started, or ones they have completed but have been returned.

        Keyword Arguments:
            user {User} -- if not provided, then will include in progress quests for all students. (default: {None})
            active_semester_only {bool} -- (default: {True})
            blocking {bool} -- Whether or not to account for blokcing quests.  This is only used if a User is provided. (default: {False})
        """
        if user is None:
            return self.get_queryset(active_semester_only).not_completed()

        # only returned quests will have a time completed, placing them on top
        qs = self.get_queryset(active_semester_only, user=user).get_user(user).not_completed()
        if blocking:
            return qs.block_if_needed()
        else:
            return qs

    def all_completed_past(self, user):
        """This user's completed submissions from before the semester they are in now.

        Args:
            user: the student whose past submissions are wanted.

        Returns:
            QuestSubmissionQuerySet: their completed submissions outside their current
            semester, awaiting-approval ones first. For someone registered in no semester
            that is every submission naming one, since the terms they were in are all behind
            them and the unstamped work is what they are doing now.
        """
        from courses.models import semester_for  # locally, since courses imports this module

        qs = self.get_queryset(exclude_quests_not_published=False).get_user(user).completed()
        return qs.get_not_semester(semester_for(user)).order_by('is_approved', '-time_approved')

    def all_completed(self, user=None, active_semester_only=True):
        qs = self.get_queryset(active_semester_only=active_semester_only,
                               exclude_quests_not_published=False,
                               user=user,
                               )
        if user is None:
            qs = qs.completed()
        else:
            qs = qs.get_user(user).completed().order_by('is_approved', '-time_approved')

        return qs

    def all_awaiting_approval(self, user=None, teacher=None, semester=None):
        """Submissions handed in and waiting for a teacher.

        Args:
            user: limit to this student's submissions, in their own semester.
            teacher: limit to the students this teacher has blocks for.
            semester: limit to one Semester's submissions, whichever semester it is.
                Archiving passes the semester being archived so a second semester's
                pending work doesn't block it (issue #2157 Phase 3).

        Returns:
            QuestSubmissionQuerySet: the matching submissions awaiting approval.
        """
        if user is not None:
            return self.get_queryset(True, user=user).get_user(user).not_approved().completed()

        qs = self.get_queryset(semester is None).not_approved().completed(SiteConfig.get().approve_oldest_first)
        if semester is not None:
            qs = qs.get_semester(semester)
        return qs.for_teacher_only(teacher)

    def all_returned(self, user=None):
        # completion date indicates the quest was submitted, but since completed
        # is false, it must have been returned.
        if user is None:
            returned_qs = self.get_queryset(True).not_completed().has_completion_date()
            # postgres places null values at the beginning.  This will move them to the extend
            # see: http://stackoverflow.com/questions/15121093/django-adding-nulls-last-to-query
            q = returned_qs.extra(select={'date_null': 'time_returned is null'})
            return q.extra(order_by=['date_null', '-time_returned'])
            # return returned_qs
        return self.get_queryset(True, user=user).get_user(user).not_completed().has_completion_date().order_by('-time_returned')

    def all_for_user_quest(self, user, quest, active_semester_only):
        return self.get_queryset(active_semester_only, user=user).get_user(user).get_quest(quest)

    def num_submissions(self, user, quest):
        qs = self.all_for_user_quest(user, quest, False)
        if qs.exists():
            max_dict = qs.aggregate(Max('ordinal'))
            return max_dict.get('ordinal__max')
        else:
            return 0

    def last_submission(self, user, quest):
        qs = self.all_for_user_quest(user, quest, False).order_by('ordinal')

        return qs.last()

    def not_submitted_or_inprogress(self, user, quest):
        """
        :return: True if the quest has not been started, or if it has been completed already
        or if it is a repeatable quest past the repeat time
        """
        num_subs = self.num_submissions(user, quest)
        if num_subs == 0:
            return True
        # check if the quest is already in progress
        try:
            self.all_not_completed(user=user).get(quest=quest)
            # if no exception is thrown it means that an inprogress submission was found
            return False
        # Unreachable: all_not_completed(user=...) is scoped to the active semester, and the partial
        # unique constraint on (user, quest, semester) for in-progress submissions (migration 0049)
        # allows at most one match -- so .get() never returns multiple. Excluded from coverage.
        except MultipleObjectsReturned:  # pragma: no cover
            return False  # multiple found
        except ObjectDoesNotExist:
            pass  # nothing found, continue

        # Handle repeatable quests with past submissions

        return quest.is_repeat_available(user)

    def create_submission(self, user, quest):
        """Create and return a new in-progress QuestSubmission of ``quest`` for ``user``.

        The submission is placed in the semester the student is registered in, with
        an ordinal continuing from the user's last submission of this quest (1 for
        a first attempt). Someone registered in none (staff trying out a quest, a
        student between terms) is in no semester, so theirs is stamped with none
        (issue #2441) rather than with a term they were never in.

        Concurrency (issue #1345): the partial unique constraints on
        QuestSubmission forbid a second *never-yet-completed* in-progress
        submission of the same quest per user/semester -- exactly what a
        concurrent "double start" (e.g. two browser tabs) would create. A separate
        constraint covers the submissions that name no semester (issue #2413),
        which Postgres would otherwise treat as all distinct. If this call loses
        that race, the existing in-progress submission is returned instead of a
        duplicate.

        :param user: the student starting the quest.
        :param quest: the Quest being started.
        :returns: the newly created ``QuestSubmission``, or the existing
            in-progress one if a concurrent request already created it.
        :raises IntegrityError: if the save fails for a reason other than the
            double-start race (no matching in-progress submission exists).
        """
        last_submission = self.last_submission(user, quest)

        if last_submission:
            ordinal = last_submission.ordinal + 1
        else:
            ordinal = 1

        from courses.models import semester_for  # locally, since courses imports this module

        # the student's own semester, not the deck's: with more than one semester open the
        # deck can't say which one this student earns XP in, but their registration can, and
        # someone holding no registration is in none
        semester = semester_for(user)
        new_submission = QuestSubmission(
            quest=quest,
            user=user,
            ordinal=ordinal,
            semester=semester,
        )
        try:
            # Wrapped in atomic() so a constraint violation doesn't break the
            # surrounding transaction (issue #1345).
            with transaction.atomic():
                # Constraint validation is skipped so the DB-level unique
                # constraint (and its race-losing IntegrityError path below)
                # stays authoritative.
                new_submission.full_clean(validate_constraints=False)
                new_submission.save()
        except IntegrityError:
            # Lost the race: another request already created the in-progress
            # submission. Return the existing one instead of a duplicate, so the
            # student is simply sent to the submission that won. Use the
            # unfiltered base manager (the default manager excludes archived and
            # unpublished quests, which would hide the row) and re-raise if
            # nothing matches -- then the error wasn't the double-start race.
            existing_submission = self.model._base_manager.filter(
                user=user,
                quest=quest,
                semester=semester,
                is_completed=False,
                first_time_completed__isnull=True,
            ).first()
            if existing_submission is None:
                raise
            return existing_submission
        return new_submission

    def calculate_xp(self, user):
        """
        Return the number of XP earned by a student for all xp-granting quests that they have completed so far.
        """
        return self.calculate_xp_to_date(user=user, date=None)

    def calculate_xp_to_date(self, user, date):
        """
        Return the number of XP earned by a student for all xp-granting quests that they have completed, up to and including the specified date.
        """
        total_xp = 0

        # Get all of the user's XP granting submissions for the active semester
        submissions_qs = self.all_approved(user, up_to_date=date).grant_xp()
        # print("\nSubmission_qs: ", submissions_qs)

        # annotate with xp_earned, since xp could come from xp_requested on the submission, or from the quest's xp value
        # take the greater value (since custom entry have the quest.xp as a minimum)
        submissions_qs = submissions_qs.annotate(xp_earned=Greatest('quest__xp', 'xp_requested'))

        # sum the xp_earned to prevent going over the max_xp per quest
        submission_xps = submissions_qs.order_by().values('quest', 'quest__max_xp').annotate(xp_sum=Sum('xp_earned'))

        for submission_xp in submission_xps:

            if submission_xp['quest__max_xp'] == -1:  # no limit
                total_xp += submission_xp['xp_sum']
            else:
                # Prevent xp going over the maximum gainable xp
                total_xp += min(submission_xp['xp_sum'], submission_xp['quest__max_xp'] or 0)  # quest__max_xp is None if quest is deleted, so `or 0`

        return total_xp

    def xp_by_registration(self, user):
        """How much of this student's quest XP they assigned to each of their course registrations.

        A quest's `max_xp` caps what it can ever be worth, however many times it was repeated,
        so the cap has to be applied to the quest as a whole before the total is split up: a
        student who spread one repeatable quest's submissions across two courses must not earn
        more from it than a student who put them all in one. Each registration therefore
        receives the capped total in proportion to what it was assigned uncapped.

        Args:
            user: the student whose XP is being divided.

        Returns:
            dict: registration id to XP, with None collecting everything left unassigned. Only the
            student's own semester counts, and only quests that grant XP.
        """
        submissions = self.all_approved(user).grant_xp().annotate(
            xp_earned=Greatest('quest__xp', 'xp_requested'),
        )
        per_quest_registration = submissions.order_by().values(
            'quest', 'quest__max_xp', 'registration',
        ).annotate(xp_sum=Sum('xp_earned'))

        return split_capped_xp_by_registration(
            (row['quest'], row['quest__max_xp'], row['registration'], row['xp_sum'])
            for row in per_quest_registration
        ).by_registration

    def xp_by_registration_series(self, user, dates):
        """How much of this student's quest XP counted toward each registration, at each of `dates`.

        What xp_by_registration() answers for one date, answered for a whole series off a single
        query (issue #2459). Charting a course's progress asks it once per class day, and
        asking the database that many times over is the cost this removes.

        It cannot be done as a running total, because a quest's cap applies to what it had
        earned *by that date*: a repeatable quest over its cap is worth its cap on every date
        after it crossed, not the sum of its submissions. So the per-quest-and-registration sums are
        accumulated in date order and the capping rule re-applied at each point.

        Args:
            user: the student whose XP is being divided.
            dates: the dates to answer for, in ascending order.

        Returns:
            list[CappedXP]: one per date, in the order the dates were given. Each carries the
            date's whole quest XP as well as the split, since capping makes the shares
            fractions whose sum need not come back to the exact figure a total is quoted as.
        """
        submissions = self.all_approved(user, active_semester_only=True).grant_xp().filter(
            # what get_completed_before() counts: an approved submission with no approval time
            # belongs to no date, so it is in no date's total
            time_approved__isnull=False,
        ).annotate(
            xp_earned=Greatest('quest__xp', 'xp_requested'),
        ).order_by('time_approved').values(
            'quest', 'quest__max_xp', 'registration', 'xp_earned', 'time_approved',
        )

        # one pass over the submissions and one over the dates, walking both forward together
        pending = list(submissions)
        position = 0
        running = {}  # (quest, registration) -> the quest's max_xp and the XP so far
        series = []
        for date in dates:
            while position < len(pending) and pending[position]['time_approved'] <= date:
                row = pending[position]
                key = (row['quest'], row['registration'])
                max_xp, xp_sum = running.get(key, (row['quest__max_xp'], 0))
                running[key] = (max_xp, xp_sum + row['xp_earned'])
                position += 1
            series.append(split_capped_xp_by_registration(
                (quest_id, max_xp, registration_id, xp_sum)
                for (quest_id, registration_id), (max_xp, xp_sum) in running.items()
            ))

        return series

    def adopt_unstamped_in_progress(self, users, semester):
        """Move the work `users` have on the go that belongs to no semester into `semester`.

        Someone registered in no semester hands work in stamped with none (issue #2441): the
        welcome quest a new student does before joining a course, or a quest marked available
        outside a course, done between terms. Once that work belongs to a semester, it is in
        neither their in-progress list (which is now their new semester's) nor their
        available list (which drops a quest they already have a submission of), so it would
        sit where nobody can reach it. Re-attaching it is what mark_returned() already does
        for a submission returned in a later semester (issue #1231).

        Both orders reach this. A student joining a course that is already running arrives
        one at a time, from the receiver on CourseStudent. A semester opening around students
        already registered in it arrives as the whole cohort at once, from the receiver on
        Semester (issue #2476).

        Only work still in progress moves. What they finished outside a semester was
        finished there, and its XP belongs to no term rather than to the one they are
        starting.

        Args:
            users: the students whose work should move: Users, their ids, or a queryset of
                either.
            semester: the Semester the work should belong to, or its id.

        Returns:
            int: how many submissions were moved.
        """
        # the base manager throughout: a submission of a quest since archived or unpublished
        # is still theirs to finish, and the default manager would leave it behind
        already_in_semester = self.model._base_manager.filter(
            user_id=OuterRef('user_id'), quest_id=OuterRef('quest_id'),
            semester=semester, is_completed=False, first_time_completed__isnull=True,
        )
        return self.model._base_manager.filter(
            user__in=users, semester__isnull=True, is_completed=False,
        ).exclude(
            # a never-completed submission can't join one already in that semester: the
            # partial unique constraint holds one per (user, quest, semester), and it is the
            # rule this would be breaking rather than an accident to work around. Correlated
            # on the user as well as the quest, since a whole cohort moves at once: one
            # student's clash must not hold back another's submission of the same quest.
            Q(first_time_completed__isnull=True) & Q(Exists(already_in_semester)),
        ).update(semester=semester)

    def remove_in_progress(self, semester=None):
        """Delete the submissions students had on the go but never completed.

        Args:
            semester: delete only the submissions belonging to this Semester. Archiving
                passes the semester it is archiving, so a deck running a second semester
                alongside keeps that one's work (issue #2157 Phase 3). None deletes every
                in-progress submission on the deck, semester or not.

        Returns:
            tuple: the (count, per-model counts) that QuerySet.delete() returns.
        """
        qs = self.all_not_completed(active_semester_only=False)
        if semester is not None:
            qs = qs.get_semester(semester)
        return qs.delete()


class QuestSubmission(models.Model):
    quest = models.ForeignKey(Quest, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="quest_submission_user", on_delete=models.CASCADE)
    ordinal = models.PositiveIntegerField(default=1,
                                          help_text='indicating submissions beyond the first for repeatable quests')
    is_completed = models.BooleanField(default=False)
    # `first_time_completed` so that repeatable quests can count time from the first submission attempt
    first_time_completed = models.DateTimeField(null=True, blank=True)
    time_completed = models.DateTimeField(null=True, blank=True)
    is_approved = models.BooleanField(default=False)
    time_approved = models.DateTimeField(null=True, blank=True)
    time_returned = models.DateTimeField(null=True, blank=True)
    timestamp = models.DateTimeField(auto_now=False, auto_now_add=True)
    updated = models.DateTimeField(auto_now=True, auto_now_add=False)
    do_not_grant_xp = models.BooleanField(default=False, help_text='The student will not earn XP for this quest.')
    # blank=True as well as null=True: a submission started while no semester is open belongs
    # to none, and full_clean() (create_submission calls it) rejects an unset non-blank field
    semester = models.ForeignKey('courses.Semester', on_delete=models.SET_NULL, null=True, blank=True)
    # Which of the student's course registrations this work counts toward (issue #2440). Null
    # means it was never assigned: work handed in before this existed, or while the deck had the
    # setting off, or by a student with only one course to count it toward. Unassigned XP is
    # shared evenly across their courses, which is what every submission used to do. It names
    # the registration rather than its course, so a registration whose course a teacher changes
    # keeps the work that counted toward it (issue #2875).
    registration = models.ForeignKey(
        'courses.CourseStudent', on_delete=models.SET_NULL, null=True, blank=True,
        help_text="The course registration this submission's XP counts toward.",
    )
    flagged_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   related_name="quest_submission_flagged_by",
                                   help_text="flagged by a teacher for follow up",
                                   on_delete=models.SET_NULL)
    # while the user is working on their submission, this will store the comment that we will
    # post when they submit. If this field currently stores a comment, we know that they are
    # currently working on a submission.
    draft_comment = models.ForeignKey(Comment, null=True, blank=True, on_delete=models.SET_NULL)
    xp_requested = models.PositiveIntegerField(
        default=0,
        help_text='The number of XP you are requesting for this submission.'
    )

    class Meta:
        ordering = ["time_approved", "time_completed"]
        constraints = [
            # A user can only have one *never-yet-completed* in-progress
            # submission of a given quest per semester. Both rows created by a
            # concurrent "double start" (issue #1345) are in that state, so the
            # race is blocked; but the condition deliberately excludes:
            # - completed submissions (``is_completed=True``), so repeatable
            #   quests still accumulate completed submissions, and
            # - *returned* submissions -- ``mark_returned()`` flips
            #   ``is_completed`` back to False, but ``first_time_completed``
            #   stays set from the first completion -- so a teacher returning
            #   an old submission of a repeatable quest while the student has a
            #   new one in progress remains a legal state (two "in progress",
            #   only one of them never-completed).
            models.UniqueConstraint(
                fields=["user", "quest", "semester"],
                condition=Q(is_completed=False) & Q(first_time_completed__isnull=True),
                name="unique_inprogress_submission_per_quest_semester",
            ),
            # The same rule for the work that belongs to no semester (issue #2413). Postgres
            # treats NULLs as distinct, so the constraint above never sees two unstamped
            # rows as a duplicate and the double-start race goes unguarded. Semester is left
            # out of the fields and pinned in the condition instead, which is the same rule
            # written so the index can compare the rows.
            models.UniqueConstraint(
                fields=["user", "quest"],
                condition=Q(is_completed=False) & Q(first_time_completed__isnull=True) & Q(semester__isnull=True),
                name="unique_inprogress_submission_per_quest_no_semester",
            ),
        ]

    objects = QuestSubmissionManager()

    def __str__(self):
        if self.ordinal > 1:
            ordinal_str = " (" + str(self.ordinal) + ")"
        else:
            ordinal_str = ""

        if self.quest:
            name = self.quest.name
        # Defensive: quest is a non-nullable CASCADE FK, so a submission always has a quest
        # (deleting a quest deletes its submissions). This fallback is unreachable, so it's
        # excluded from coverage rather than tested with an impossible state.
        else:  # pragma: no cover
            name = "[DELETED QUEST]"
        name += ordinal_str
        return name

    def quest_name(self):
        if self.quest:
            return self.quest.name
        # Unreachable for the same reason as __str__ above (non-nullable CASCADE quest FK).
        else:  # pragma: no cover
            return "[DELETED QUEST]"

    def get_absolute_url(self):
        return reverse('quests:submission', kwargs={'submission_id': self.id})

    def mark_completed(self, xp_requested=0):
        self.is_completed = True
        self.time_completed = timezone.now()
        self.user.profile.time_of_last_submission = self.time_completed
        self.user.profile.save()
        # this is only set the first time, so it can be referenced to
        # when calculating repeatable quests
        if self.first_time_completed is None:
            self.first_time_completed = self.time_completed
        self.draft_comment = None  # clear draft stuff
        self.xp_requested = xp_requested
        self.save()

    def mark_approved(self, transfer=False):
        """Approve this submission: grant its XP, and any badges it newly qualifies for.

        All of it in one transaction, because saving the submission is what tells the
        prerequisites app to rebuild this student's cache of available quests, and that
        rebuild reads the XP this approval grants. The task is dispatched through
        prerequisites.tasks.TransactionAwareTask, which hands it to celery on commit, so
        one transaction around the whole thing is what holds it back until the new XP is
        written. Saving outside one dispatches it immediately (Django runs an on_commit
        callback right away when nothing is open), and the worker then reads the XP from
        before the approval: a quest waiting on the rank the student just reached is
        computed as still locked and stays missing from their Available tab (#2722).

        Args:
            transfer (bool): True when the XP is not being granted, which is how a skipped quest
                and a transferred one are approved: the submission is marked done without the
                student earning anything for it.

        Returns:
            None: the submission is updated in place.
        """
        with transaction.atomic():
            self.is_completed = True  # might have been false if returned
            self.is_approved = True
            self.time_approved = timezone.now()
            self.do_not_grant_xp = transfer
            self.save()
            # update badges
            BadgeAssertion.objects.check_for_new_assertions(self.user, transfer=transfer)
            self.user.profile.xp_invalidate_cache()  # recalculate XP

    def mark_returned(self):
        """Send this submission back to the student for another go, and take its XP back.

        The submission leaves the approved state, its XP stops counting toward the student's
        total, and it is re-attached to the semester the student is in now.

        Returns:
            None: the submission is updated in place.
        """
        # Whether this return takes any XP back: only an approved submission was worth any, and
        # that is what decides whether the available-quest cache needs rebuilding below.
        was_approved = self.is_approved
        self.is_completed = False
        self.is_approved = False
        self.do_not_grant_xp = False
        self.time_returned = timezone.now()
        # Re-attach the submission to the semester the student is in now (issue #1231). A quest
        # completed in a past (now archived) semester and returned for a redo would otherwise stay
        # linked to the old semester, so it never appeared in the student's current in-progress
        # list and, once re-approved, granted its XP in the archived semester. Returning always
        # happens "now", so the redo belongs to whatever semester the student is in at this point.
        from courses.models import semester_for  # locally, since courses imports this module

        # The rebuild is queued here rather than left to the post_save signal, which skips a
        # submission that is not both completed and approved: a returned one is neither, so nothing
        # else asks for it. Without it the XP comes off while the cache keeps saying the student
        # qualifies, so a quest behind a rank they no longer hold stays in their Available tab.
        # Only for a return that takes XP back: closing a suspended deck returns every submission
        # still awaiting approval (tenant.notices), none of which was ever worth any XP, and a full
        # recalculation each would be hundreds of them for nothing. One transaction for the same
        # reason mark_approved() uses one, so the rebuild is handed over only once the XP this
        # return takes back has been written (#2722).
        from prerequisites.tasks import update_quest_conditions_for_user  # locally: it imports this module

        with transaction.atomic():
            self.semester = semester_for(self.user)
            self.full_clean()
            self.save()
            self.user.profile.xp_invalidate_cache()  # recalculate XP
            if was_approved:
                update_quest_conditions_for_user.apply_async(args=[self.user_id], queue='default')

    def is_awaiting_approval(self):
        return self.is_completed and not self.is_approved

    def is_returned(self):
        return self.time_completed is not None and not self.is_completed

    def get_comments(self):
        """Return this submission's comments, ready to render.

        The manager prefetches what the comments template reads off each comment (its attached
        documents and its published question answers), so a submission with a long comment
        thread does not cost a query per comment.

        Newest first, unless the deck's Site Configuration asks for the oldest first (#1234).

        Returns:
            QuerySet[Comment]: the comments targeting this submission.
        """
        comments = Comment.objects.all_with_target_object(self)
        if SiteConfig.get().submission_comments_oldest_first:
            return comments.order_by('timestamp')
        return comments

    def _fix_ordinal(self):
        # NOTE: There is a rare bug that we are unable to reproduce as of the moment where a QuestSubmission has the same ordinal.
        # This is just a temporary hack where it will automatically fix the incorrect ordinal
        # See issue for context: https://github.com/bytedeck/bytedeck/issues/1260
        broken_ordinal_start = self.ordinal - 1
        submissions = QuestSubmission.objects.filter(quest=self.quest, user=self.user, ordinal__gte=self.ordinal - 1).order_by('time_completed')

        for submission in submissions:
            submission.ordinal = broken_ordinal_start
            submission.save()

            broken_ordinal_start += 1

    def get_previous(self):
        """ If this is a repeatable quest and has been completed already, return that previous submission """

        if self.ordinal is None or self.ordinal <= 1:
            return None

        try:
            return QuestSubmission.objects.get(quest=self.quest, user=self.user, ordinal=self.ordinal - 1)
        except QuestSubmission.DoesNotExist:
            # Dropping a submission leaves a gap in the ordinals, so the one before may be gone.
            return None
        except QuestSubmission.MultipleObjectsReturned:
            self._fix_ordinal()

        # Attempt to fetch to previoius after the ordinals are fixed
        self.refresh_from_db()
        return self.get_previous()

    def get_minutes_to_complete(self):
        """Returns the difference in minutes between first_time_complete and the (creation) timestamp.
        If the submission was returned then return None.
        """
        if not self.first_time_completed:
            return None

        minutes = (self.first_time_completed - self.timestamp).total_seconds() / 60
        return minutes
