from django.dispatch import receiver
from django.db.models.signals import post_save, post_delete

from djcytoscape.models import CytoScape
from siteconfig.models import SiteConfig
from badges.models import Badge
from quest_manager.models import Category, Quest
from courses.models import Rank
from prerequisites.models import Prereq

from djcytoscape.tasks import queue_regeneration
from utilities.signals import disable_for_loaddata


def regenerate_related_maps(instance):
    """ Helper function for models that can exist as CytoElements.
    Attach to a models [post_save, pre_delete] signal to regenerate all related maps when
    said model is updated or deleted.

    A map that already has a regeneration waiting to run is left to it instead of being
    given a second one. One edit fires this several times over (the quest, then each of
    its prereqs) and a bulk operation such as a library import fires it a great many
    times, and each of those rebuilds the whole map from scratch (#2658).

    Args:
        instance: the Quest, Badge or Rank that was saved or deleted, or for a Prereq,
            the parent object it belongs to.
    """
    if not SiteConfig.get().map_auto_update:
        return

    # the maps with something to redraw; of several saves arriving together, the first claims
    # each map and the rest are collapsed into the rebuild it queues
    queue_regeneration(CytoScape.objects.get_maps_to_regenerate_for(instance).values_list('id', flat=True))


@receiver([post_save, post_delete], sender=Badge)
@receiver([post_save, post_delete], sender=Quest)
@receiver([post_save, post_delete], sender=Rank)
@disable_for_loaddata
def badge_regenerate_related_maps(sender, instance, **kwargs):
    """ Regenerates any related map(s) when either a badge, quest, or rank is saved/deleted. """
    regenerate_related_maps(instance)


@receiver([post_save, post_delete], sender=Prereq)
@disable_for_loaddata
def prereq_regenerate_related_maps(sender, instance, **kwargs):
    """ Regenerates any related map(s) when a prereq is saved or deleted. """

    # get parent object of prereq
    model_class = instance.parent_content_type.model_class()

    try:
        object_ = model_class.objects.get(id=instance.parent_object_id)

    # means this signal was called when object_ was deleted
    except model_class.DoesNotExist:
        return

    regenerate_related_maps(object_)


@receiver(post_save, sender=Category)
@disable_for_loaddata
def campaign_regenerate_related_maps(sender, instance, **kwargs):
    """Regenerates the maps a campaign's quests are drawn on, or would join, when the campaign is saved.

    A map draws only active quests, and a quest in an unpublished campaign isn't active, so a
    campaign's published state decides whether its quests are drawn at all. Publishing it is
    the change that puts them on a map, yet ``Category.publish_with_quests`` saves only its
    draft quests, and ticking Published on the campaign's form saves none, so the quests' own
    signal can't be relied on here (#2965). A campaign's title is also drawn, as the label of
    the box around its quests.

    Each quest's maps are claimed once by ``regenerate_related_maps``, so a campaign of many
    quests on one map still queues a single rebuild of it.
    """
    for quest in instance.quest_set.all():
        regenerate_related_maps(quest)
