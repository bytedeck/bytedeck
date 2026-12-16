import json
from django.http import HttpResponseRedirect
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist
from django.http import Http404
from django.shortcuts import render, redirect, get_object_or_404, reverse
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_POST
from django.views.generic import ListView
from django.views.generic.edit import UpdateView, DeleteView, FormView
from django.urls import reverse_lazy
from django.utils.html import format_html

from hackerspace_online.decorators import staff_member_required

from badges.models import BadgeAssertion
from quest_manager.models import QuestSubmission, Quest
from siteconfig.models import SiteConfig
from utilities.html import link_to
from tenant.views import NonPublicOnlyViewMixin, non_public_only_view

from .models import CytoScape
from .forms import GenerateQuestMapForm, QuestMapForm
from .tasks import regenerate_all_maps

User = get_user_model()


def map_ids_redrawn_for(object_):
    """The ids of the maps a change to `object_` rebuilds, as things stand.

    These are the maps the map signals queue (`CytoScapeManager.get_maps_to_regenerate_for`):
    the ones drawing the object, and the ones drawing its prerequisites, where it joins a map.

    Args:
        object_: a Quest, Badge or Rank.

    Returns:
        set: the map ids; empty for an object just deleted, which has no pk left.
    """
    if object_.pk is None:
        return set()
    return set(CytoScape.objects.get_maps_to_regenerate_for(object_).values_list('id', flat=True))


def message_maps_being_updated(request, map_ids):
    """Tell the teacher which maps are being rebuilt, each name linked to its map.

    Args:
        request (HttpRequest): the request to add the message to.
        map_ids (set): the maps being rebuilt; no message when empty.
    """
    if map_ids:
        maps = CytoScape.objects.filter(id__in=map_ids)
        messages.success(request, format_html("These maps are being updated: {} ", maps.get_maps_as_formatted_string()))


class UpdateMapMessageMixin:
    """For the forms that change or delete something maps draw (a badge, quest or rank), whose
    saves rebuild maps through the map signals: names the maps being rebuilt in a message.
    """
    def form_valid(self, *args, **kwargs):
        """Save as the view does, then name every map the change is rebuilding.

        Those are the maps from before the change and after it (#2847). Before, for the maps the
        object leaves or is deleted from; after, for the maps it joins through a prerequisite it
        has just been given, which drew nothing of it until now.

        Returns:
            HttpResponse: the view's own response.
        """
        if not SiteConfig.get().map_auto_update:
            return super().form_valid(*args, **kwargs)

        map_ids = map_ids_redrawn_for(self.object)
        response = super().form_valid(*args, **kwargs)
        message_maps_being_updated(self.request, map_ids | map_ids_redrawn_for(self.object))
        return response


@method_decorator(staff_member_required, name='dispatch')
class ScapeUpdate(NonPublicOnlyViewMixin, UpdateView):
    model = CytoScape
    form_class = QuestMapForm

    @method_decorator(staff_member_required)
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def form_valid(self, form):
        response = super().form_valid(form)
        self.object.regenerate()
        return response


@method_decorator(staff_member_required, name='dispatch')
class ScapeDelete(NonPublicOnlyViewMixin, DeleteView):
    model = CytoScape
    success_url = reverse_lazy('djcytoscape:list')

    @method_decorator(staff_member_required)
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)


class ScapeList(NonPublicOnlyViewMixin, LoginRequiredMixin, ListView):
    model = CytoScape


@non_public_only_view
@login_required
def index(request):
    scape_list = CytoScape.objects.all()

    context = {
        'scape_list': scape_list,
    }
    return render(request, 'djcytoscape/index.html', context)


@non_public_only_view
@login_required
def quest_map(request, scape_id):
    return quest_map_personalized(request, scape_id, None)


def _quest_status_ids(user):
    """Split the quests this student has handed in into approved and still-waiting.

    Covers their WHOLE history rather than the semester they are in now (#2678): a map is a
    picture of what they have done, and work from an earlier term is no less done for the
    term having ended.

    A quest with an approved submission counts as approved even when a later repeat of it is
    waiting, so a quest that has ever counted for them keeps saying so rather than flipping
    back on a resubmission.

    Args:
        user: the student whose map is being drawn.

    Returns:
        tuple[list[int], list[int]]: the quest ids to mark approved, and those to mark
        awaiting approval. Sorted, so the rendered page is identical between requests.
    """
    # is_completed means handed in; is_approved is the teacher's decision on it. One query
    # over both, rather than one per status. order_by() drops the manager's default ordering,
    # which the database would have to sort the student's whole submission history to honour:
    # the rows go into sets here, and the ids come back out sorted.
    handed_in = QuestSubmission.objects.all_completed(user=user, active_semester_only=False).order_by()
    approved, awaiting = set(), set()
    for quest_id, is_approved in handed_in.values_list('quest_id', 'is_approved'):
        (approved if is_approved else awaiting).add(quest_id)
    return sorted(approved), sorted(awaiting - approved)


def _earned_badge_ids(user):
    """The badges this student holds, for colouring the badge nodes on a map (#2678).

    Badges appear on maps alongside quests, and they earn the same green: a badge is either
    granted or not, with nothing corresponding to a submission waiting on a teacher, so no
    badge is ever yellow.

    All-time for the same reason quests are: a badge earned last term is still theirs.

    Args:
        user: the student whose map is being drawn.

    Returns:
        list[int]: the badge ids to mark earned, sorted and deduplicated (a badge granted
        more than once is one node on the map).
    """
    assertions = BadgeAssertion.objects.get_queryset(active_semester_only=False).get_user(user)
    return sorted(set(assertions.values_list('badge_id', flat=True)))


@non_public_only_view
@login_required
def quest_map_personalized(request, scape_id, user_id):
    if user_id is None:
        user = request.user
    else:
        user = get_object_or_404(User, id=user_id)

    # other than staff, only users can see their own personalized map
    if user == request.user or request.user.is_staff:
        # do not personalize for staff accounts
        if not user.is_staff:
            approved_quest_ids, awaiting_quest_ids = _quest_status_ids(user)
            earned_badge_ids = _earned_badge_ids(user)
            personalized_user = user
        else:
            approved_quest_ids, awaiting_quest_ids, earned_badge_ids = [], [], []
            personalized_user = None

        scape = get_object_or_404(CytoScape, id=scape_id)

        if scape.elements_json is None or scape.class_styles_json is None:
            scape.update_cache()

        context = {
            'scape': scape,
            # Parsed here so the template can hand them to json_script, which escapes <, > and &
            # on the way into the page: a name holding "</script>" cannot end the block (#2519).
            'elements': json.loads(scape.elements_json),
            'class_styles': json.loads(scape.class_styles_json),
            'approved_quests': approved_quest_ids,
            'awaiting_approval_quests': awaiting_quest_ids,
            'earned_badges': earned_badge_ids,
            'fullscreen': True,
            'personalized_user': personalized_user,
        }

        return render(request, 'djcytoscape/quest_map.html', context)
    else:
        raise Http404()


@non_public_only_view
@login_required
def quest_map_interlink(request, ct_id, obj_id, originating_scape_id):
    try:
        scape = CytoScape.objects.get(initial_content_type=ct_id, initial_object_id=obj_id)
        return quest_map(request, scape.id)
    except ObjectDoesNotExist:
        if request.user.is_staff:
            # the map doesn't exist, so ask to generate it.
            return ScapeGenerateMap.as_view()(request, ct_id=ct_id, obj_id=obj_id, scape_id=originating_scape_id)
        else:
            raise Http404


@non_public_only_view
@login_required
def primary(request):
    # Check if a map has been created, if not, generate it from the default Welcome quest
    # the Welcome quests should have been created via data migration when the tenant was created
    if not CytoScape.objects.exists() and Quest.objects.filter(import_id='bee53060-c332-4f75-85e1-6a8f9503ebe1').exists():
        welcome_quest = Quest.objects.get(import_id='bee53060-c332-4f75-85e1-6a8f9503ebe1')
        CytoScape.generate_map(welcome_quest, 'Main')

    try:
        scape = CytoScape.objects.get(is_the_primary_scape=True)
        return quest_map(request, scape.id)
    except ObjectDoesNotExist:
        return ScapeGenerateMap.as_view()(request)


class ScapeGenerateMap(NonPublicOnlyViewMixin, FormView):
    form_class = GenerateQuestMapForm
    template_name = 'djcytoscape/generate_new_form.html'

    @method_decorator(staff_member_required)
    def dispatch(self, *args, **kwargs):
        """
        :param request:
        :param ct_id: Content Type for Generic Foreign Key (initial object)
        :param obj_id: Object ID for Generic Foreign Key (initial object)
        :param scape_id: originating scape/quest
        :return:
        """
        self.ct_id = kwargs.get('ct_id')
        self.obj_id = kwargs.get('obj_id')
        self.scape_id = kwargs.get('scape_id')
        self.autobreak = kwargs.get('autobreak', True)
        self.interlink = False

        return super().dispatch(*args, **kwargs)

    def get_form_kwargs(self):
        """The form's arguments, pre-filled from the URL when a map link led here.

        With a content type and object id (a map transition whose map doesn't exist yet), the
        object is the form's initial Initial Object; with a map id, that map is its initial
        Parent Quest Map. Either raises a 404 if it names nothing, and so does a content type
        that isn't one a map can start from.

        Returns:
            dict: the FormView's keyword arguments, plus ``autobreak`` and the pre-filled
            ``initial`` values.
        """
        kwargs = super().get_form_kwargs().copy()
        kwargs['autobreak'] = self.autobreak

        if self.ct_id and self.obj_id:
            # Only a model a map can start from. The ids come from the URL and the form shows
            # the object it's given in its Initial Object dropdown, so looking up any other
            # content type would let an edited link show any object's name, other decks' too.
            ct = get_object_or_404(ContentType.objects.filter(CytoScape.ALLOWED_INITIAL_CONTENT_TYPES), pk=self.ct_id)
            obj = get_object_or_404(ct.model_class(), pk=self.obj_id)
            kwargs['initial']['initial_content_object'] = obj

        if self.scape_id:
            kwargs['initial']['parent_scape'] = get_object_or_404(CytoScape, pk=self.scape_id)
            self.interlink = True

        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs).copy()
        ctx['interlink'] = self.interlink
        return ctx

    def form_valid(self, form):  # virtually the same as super().form_valid except we're caching form.save() obj for get_success_url()
        self.object = form.save()
        messages.success(
            self.request,
            format_html("New map {} was successfully generated.", link_to(self.object, self.object.name)),
        )
        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        return reverse('djcytoscape:quest_map', args=[self.object.id])


@non_public_only_view
@staff_member_required
@require_POST
def regenerate(request, scape_id):
    scape = get_object_or_404(CytoScape, id=scape_id)
    try:
        scape.regenerate()
    except scape.InitialObjectDoesNotExist:
        messages.warning(request, f"The initial object for the {scape.name} Map no longer exists. The map has now been removed too.")
        return redirect('djcytoscape:primary')

    return redirect('djcytoscape:quest_map', scape_id=scape.id)


@non_public_only_view
@staff_member_required
@require_POST
def regenerate_all(request):
    # Offload to celery: regenerating maps builds each map's full graph JSON in memory, so
    # doing it in the request would scale a single web request's memory with the number and
    # size of maps -- one of the per-request memory blowups tracked in #2081. The task
    # regenerates each map, deletes any whose initial object no longer exists, and notifies
    # the requesting user of failures and completion.
    messages.info(request, "Map regeneration is being processed in the background. You'll be notified when it's complete.")
    regenerate_all_maps.apply_async(args=[request.user.id], queue='default')

    return redirect('djcytoscape:primary')
