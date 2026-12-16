import json
import logging
import re

import random
from badges.models import Badge
from courses.models import Rank
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.urls import reverse
from django.db import DatabaseError, IntegrityError, models, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from url_or_relative_url_field.fields import URLOrRelativeURLField

from quest_manager.models import Category
from siteconfig.models import SiteConfig

logger = logging.getLogger(__name__)


def clean_JSON(dirty_json_str):
    """ Takes a poorly formatted JSON string and cleans it up a bit:
    - double quote all keys,
    - replace single quotes with double quotes,
    - remove trailing commas after last element, and
    - wrap in braces if needed
    """
    txt = dirty_json_str.strip()

    # remove trailing comma
    if txt[-1] == ",":
        txt = txt[:-1]

    # remove trailing comma before closing brace or square bracket
    regex = r"(,)\s*[\]}]"
    txt = re.sub(regex, '', txt)

    # Add enclosing braces if not present
    if txt[0] != "{":
        txt = "{" + txt

    if txt[-1] != "}":
        txt += "}"

    # Find unquoted keys and add quotes:
    # https://regex101.com/r/oV0udR/1
    regex = r"([{,]\s*)([^\"':]+)(\s*:)"
    subst = "\\1\"\\2\"\\3"
    txt = re.sub(regex, subst, txt, 0)

    # replace single quotes with double quotes:
    txt = txt.replace("\'", "\"")

    return txt


class CytoElementQuerySet(models.query.QuerySet):
    def all_scape(self, scape_id):
        return self.filter(scape_id=scape_id)

    def all_parent(self, data_parent_id):
        return self.filter(data_parent_id=data_parent_id)

    def nodes(self):
        return self.filter(group=CytoElement.NODES)


class CytoElementManager(models.Manager):
    def get_queryset(self):
        return CytoElementQuerySet(self.model, using=self._db)

    def all_for_scape(self, scape):
        return self.get_queryset().all_scape(scape.id)

    def get_random_node(self, scape):
        qs = self.get_queryset().nodes().all_scape(scape.id)
        count = qs.count()
        random_index = random.randint(0, count - 1)
        return qs[random_index]

    def get_random_node_triangular_distribution(self, scape):
        qs = self.get_queryset().nodes().all_scape(scape.id)
        count = qs.count()
        random_index = int(random.triangular(0, count - 1, count / 2))
        return qs[random_index]

    def all_for_campaign(self, scape, data_parent):
        return self.all_for_scape(scape).all_parent(data_parent.id)


class CytoElement(models.Model):
    NODES = 'nodes'
    EDGES = 'edges'
    GROUP_CHOICES = ((NODES, 'nodes'), (EDGES, 'edges'))
    # name = models.CharField(max_length=200)
    scape = models.ForeignKey('CytoScape', on_delete=models.CASCADE)
    selector_id = models.CharField(
        max_length=16, blank=True, null=True,
        help_text="unique id in the form of 'model-#' where the model = Quest (etc) and # = object id."
    )
    group = models.CharField(max_length=6, choices=GROUP_CHOICES, default=NODES)
    # TODO: make a callable for limit choices to, so that limited to nodes within the same scape
    data_parent = models.ForeignKey('self', blank=True, null=True, related_name="parents",
                                    limit_choices_to={'group': NODES},
                                    help_text="indicates the compound node parent; blank/null => no parent",
                                    on_delete=models.CASCADE)
    data_source = models.ForeignKey('self', on_delete=models.CASCADE, blank=True, null=True, related_name="sources",
                                    help_text="edge comes from this node")
    data_target = models.ForeignKey('self', on_delete=models.CASCADE, blank=True, null=True, related_name="targets",
                                    help_text="edge goes to this node")
    data_dict = models.TextField(blank=True, null=True,
                                 help_text="python dictionary stored as string: {'key1':'value1', 'key2':'value2'}")
    selected = models.BooleanField(default=False)
    selectable = models.BooleanField(default=True)
    locked = models.BooleanField(default=False)
    grabbable = models.BooleanField(default=True)
    classes = models.CharField(max_length=250, blank=True, null=True,
                               help_text="a space separated list of css class names for the element")
    id_styles = models.TextField(blank=True, null=True,
                                 help_text="styles specific to this node (using id selector)")
    label = models.CharField(max_length=50, blank=True, null=True,
                             help_text="if present, will be used as node label instead of id")
    min_len = models.IntegerField(default=1,
                                  help_text="number of ranks to keep between the source and target of the edge")
    href = URLOrRelativeURLField(blank=True, null=True, max_length=50)
    is_transition = models.BooleanField(default=False,
                                        help_text="Whether this node transitions to a new map")
    objects = CytoElementManager()

    class Meta:
        # elements neet to be ordered with nodes first, then edges, or the edges might try to
        # connect nodes that don't exist yet and mess up creation of the cytoscape
        # e.g. https://stackoverflow.com/questions/60825627/cytoscape-js-and-dagre-result-in-one-node-positioned-awkwardly

        # nodes then edges, then nodes without a parent, which might be a compound (campaign) node and need to come before
        # other nodes within that comound node (campaign)

        # `id` is the final tiebreaker so this is a *total* order: without it, sibling elements
        # (same group and data_parent — e.g. every top-level node, whose data_parent is NULL) come
        # back in whatever order Postgres happens to return, which shifts as regenerate() deletes and
        # recreates rows. Cytoscape's dagre layout breaks ties between same-rank nodes by their input
        # order, so that unstable emission order made the map toggle between layouts on each
        # regeneration. Ordering by id (i.e. deterministic creation order) makes the emitted JSON —
        # and therefore the rendered layout — identical every time. Issue #1977.
        ordering = ['-group', models.F('data_parent').asc(nulls_first=True), 'id']

    def __str__(self):
        if self.group == self.NODES:
            return str(self.id) + ": " + str(self.label)
        else:
            return str(self.id) + ": " + str(self.data_source.id) + "->" + str(self.data_target.id)

    def has_parent(self):
        return self.data_parent is not None

    def is_edge(self):
        """Edges will have a source and target"""
        return self.data_source and self.data_target

    def is_node(self):
        """Anything that is not an edge.  Includes compound nodes (i.e. campaigns/Categories)"""
        return not self.is_edge()

    def is_parent(self):
        """This node represents a campaign, and is the parent of a compound node"""
        return CytoElement.objects.filter(data_parent=self).exists()

    def json_dict(self):
        """ Returns a json serializable python dictionary representing this element as a djcytoscape node or edge
        resulting in something like:
        {
            "data": {
                "id": 2107,
                "label": "Badge: ByteDeck Proficiency* (2)",
                "href": "/maps/2/1/1/",
                "Badge": 1
            },
            "classes": "Badge link"
        }
        """
        data = {"id": self.id}

        if self.label:
            data["label"] = self.label

        if self.has_parent():
            data["parent"] = self.data_parent.id

        elif self.is_edge():
            data["source"] = self.data_source.id
            data["target"] = self.data_target.id
            if self.min_len and self.min_len != 1:  # 1 is default, not needed:
                data["minLen"] = str(self.min_len)
            # json_str += "        edgeWeight: 1, \n"  # '" + str(self.edge_weight) + "',\n"
        if self.href:
            data["href"] = self.href
        if self.selector_id:
            # selector_id will be something like "Quest: 342"
            key = self.selector_id.split(":")[0].strip()
            value = self.selector_id.split(":")[1].strip()  # this is the pk/id of the quest or badge
            data[key] = int(value)

        json_dict = {"data": data}

        if self.classes:
            json_dict["classes"] = self.classes

        return json_dict

    def json(self):
        return json.dumps(self.json_dict())

    def convert_to_transition_node(self, obj, scape):
        """ If this obj is a transition node (to a new map), convert it."""
        ct = ContentType.objects.get_for_model(obj)

        self.href = reverse('maps:quest_map_interlink', args=[ct.id, obj.id, scape.id])
        self.classes = "link child-map"
        self.is_transition = True
        self.save()

    @staticmethod
    def generate_selector_id(obj):
        """
        unique id in the form of 'model: #' where the model = Quest (etc) and # = object id.
        Examples: Quest: 21 or Badge: 5
        # Todo, this seems uneccessary, because we just have to parse it when building the json dict.
        # Just save the model name and the id seperately?
        """
        return CytoElement.generate_selector_id_for(type(obj), obj.id)

    @staticmethod
    def generate_selector_id_for(model_class, object_id):
        """The same selector id as `generate_selector_id`, from a model and an id.

        For a caller that holds those without the object: a Prereq's generic foreign key
        columns, say, which name their target without loading it.

        Args:
            model_class: the model the object is an instance of.
            object_id: the object's primary key.

        Returns:
            str: the selector id, e.g. "Quest: 21".
        """
        return str(model_class.__name__) + ": " + str(object_id)

    @staticmethod
    def get_selector_styles_json_dict(selector, styles):
        if styles:
            json_dict = {}
            json_dict['selector'] = selector
            styles = clean_JSON(styles)
            json_dict['style'] = json.loads(styles)
            return json_dict
        else:
            return None


class TempCampaignNode:
    def __init__(self, id_, prereq_node_id=None):
        self.id = id_
        self.prereq_node_ids = []
        self.reliant_node_ids = []
        if prereq_node_id:
            self.prereq_node_ids.append(prereq_node_id)

    def __str__(self):
        return str(self.id)


class TempCampaign:
    """
    Temporary structure used to help build the cytoscape, generates lists for each campaign to make it easier to
    properly generate edges to give the desired layout.
    """

    def __init__(self, parent_node_id):
        self.node_id = parent_node_id  # Campaigns are parent/compound nodes
        self.campaign_reliant_node_ids = []
        self.nodes = []  # a list of TempCampaignNodes (representing quests) in the Campaign

    def __str__(self):
        tmp_str = "Parent: " + str(self.node_id)
        if self.nodes:
            for node in self.nodes:
                tmp_str += " Child:" + str(node)
        else:
            tmp_str += " No children"
        return tmp_str

    def add_node(self, node_id, prereq_node_id):
        # if node already exists, add to existing node data
        existing_node = self.get_node(node_id)
        if existing_node:
            existing_node.prereq_node_ids.append(prereq_node_id)
        else:
            new_node = TempCampaignNode(node_id, prereq_node_id)
            self.nodes.append(new_node)

    def add_reliant(self, node_id, reliant_node_id):
        """ Adds nodes the the temp campaign for later cleanup

        Args:
            node_id (int): the source node that is in this campaign
            reliant_node_id (int): the target node that has the source as a prerequisite.  This node also be in the campaign, or may not.
        """
        node = self.get_node(node_id)
        node.reliant_node_ids.append(reliant_node_id)

    def add_campaign_reliant(self, reliant_node_id):
        """ Add nodes that are directly reliant on the Campaign, i.e. this campaign is a prereq"""
        self.campaign_reliant_node_ids.append(reliant_node_id)

    def get_last_node(self):
        return self.nodes[-1]

    def get_first_node(self):
        return self.nodes[0]

    def get_node(self, node_id):
        for node in self.nodes:
            if node.id == node_id:
                return node
        return None

    def get_next_node(self, current_node):
        next_loc = self.nodes.index(current_node) + 1
        if len(self.nodes) > next_loc:
            return self.nodes[next_loc]

    def get_all_prereq_ids(self):
        all_prereq_ids = []
        for node in self.nodes:
            all_prereq_ids += node.prereq_node_ids
        return all_prereq_ids

    def get_all_reliant_ids(self):
        all_reliant_ids = []
        for node in self.nodes:
            all_reliant_ids += node.reliant_node_ids
        return all_reliant_ids

    def has_internal_prereq(self, node):
        for internal_node in self.nodes:
            if internal_node.id in node.prereq_node_ids:
                return True
        return False

    def has_internal_reliant(self, node):
        for internal_node in self.nodes:
            if internal_node.id in node.reliant_node_ids:
                return True
        return False

    def get_common_reliant_node_ids(self):
        """
        :return: return nodes that are reliant on ALL nodes within the campaign, excluded from this requirement
        are nodes that have an internal reliant node, which itself will have this common external reliant.
        """
        common_reliant_ids = []
        # print(self.get_all_reliant_ids())
        for reliant_id in set(self.get_all_reliant_ids()):
            count = 0
            for node in self.nodes:
                if reliant_id in node.reliant_node_ids or self.has_internal_reliant(node):
                    count += 1
            if count == len(self.nodes):
                common_reliant_ids.append(reliant_id)
        return common_reliant_ids

    def get_common_prereq_node_ids(self):
        """
        :return: return nodes that are a prerequisite to ALL nodes within the campaign, excluded form requirement of
        having this common prereq are nodes with a prereq already internal to the campaign (which itself will share
        this common prereq)
        """
        common_prereq_ids = []
        # print(self.get_all_prereq_ids())
        for prereq_id in set(self.get_all_prereq_ids()):
            external_count = 0
            internal_count = 0
            for node in self.nodes:
                if prereq_id in node.prereq_node_ids:
                    external_count += 1
                elif self.has_internal_prereq(node):
                    internal_count += 1
            # Need more than one or kind of pointless to say the campaign is reliant, when one one quest!
            if external_count > 1 and (external_count + internal_count) == len(self.nodes):
                common_prereq_ids.append(prereq_id)
        return common_prereq_ids

    def is_non_sequential(self):
        # If there is at least one common prereq node
        return self.get_common_prereq_node_ids() is True


class CytoScapeQueryset(models.QuerySet):

    def get_maps_as_formatted_string(self):
        """Name every map in this queryset as a list of links, read as a sentence.

        Each map is linked to its own page, and the names are joined the way the count
        calls for::

            [map1]                  ->  map1
            [map1, map2]            ->  map1 and map2
            [map1, map2, ..., mapN] ->  map1, map2, ..., and mapN

        Returns:
            SafeString | None: the linked names, safe to render, with each map's own name
            escaped; None when the queryset is empty.
        """
        # format_html rather than an f-string: the result is handed to a django message, which
        # renders markup only when it is marked safe, and which escapes the map name on the way in.
        names = [format_html('<a href="{}">{}</a>', scape.get_absolute_url(), str(scape)) for scape in self]

        if self.count() == 0:
            return None
        elif self.count() == 1:
            return names[0]
        # oxford comma not applicable
        elif self.count() == 2:
            return format_html('{} and {}', *names)
        # oxford comma. str.join would drop the safeness the links were just built with.
        else:
            return format_html(
                '{}, and {}',
                format_html_join(', ', '{}', ((name,) for name in names[:-1])),
                names[-1],
            )


class CytoScapeManager(models.Manager):

    def get_queryset(self):
        return CytoScapeQueryset(self.model, using=self._db)

    def get_map_for_init(self, initial_object):
        """Return the map that this object initiates, else return None"""
        ct = ContentType.objects.get_for_model(initial_object)
        try:
            return self.get_queryset().get(initial_object_id=initial_object.id, initial_content_type=ct)
        except ObjectDoesNotExist:
            return None

    def get_related_maps(self, object_):
        """ returns all CytoScape maps associated with object as a queryset """
        return self._maps_drawing([CytoElement.generate_selector_id(object_)])

    def get_maps_to_regenerate_for(self, object_):
        """The maps a change to `object_` should rebuild: the ones drawing it, and the ones
        drawing its prerequisites.

        The prerequisites are what make this more than `get_related_maps`. A map draws only
        objects that are active, so a draft quest is drawn on no map, and asking which maps
        draw it answers "none" for the one change that should put it on one: publishing it
        (#2663). Where it lands is not a mystery, though. A map is built by walking forward
        from its initial object to the objects that rely on what it has already drawn, so a
        quest joins a map exactly where one of its prerequisites already sits, and those
        maps are the ones with something new to draw.

        Reading the prerequisites rather than every map also keeps the answer honest in the
        other direction: a quest waiting behind a prerequisite that is itself off the map
        has nothing to add to any map, and gets none.

        Args:
            object_: the Quest, Badge or Rank that changed.

        Returns:
            QuerySet: the CytoScape maps to rebuild, without duplicates.
        """
        selector_ids = [CytoElement.generate_selector_id(object_)]

        # Rank has no prerequisites of its own (only Quest and Badge carry HasPrereqsMixin),
        # so it contributes just its own node.
        prereqs = object_.prereqs() if hasattr(object_, 'prereqs') else []

        for prereq in prereqs:
            for content_type_id, object_id in (
                (prereq.prereq_content_type_id, prereq.prereq_object_id),
                (prereq.or_prereq_content_type_id, prereq.or_prereq_object_id),
            ):
                # built from the generic foreign key's own columns rather than by following
                # it. The model and the id are all a selector needs, and ContentType.get_for_id
                # is cached for the process, so a run of saves does not pay a query per
                # prerequisite; a Prereq whose target is gone is simply skipped.
                if content_type_id is not None and object_id is not None:
                    model_class = ContentType.objects.get_for_id(content_type_id).model_class()
                    selector_ids.append(CytoElement.generate_selector_id_for(model_class, object_id))

        return self._maps_drawing(selector_ids)

    def _maps_drawing(self, selector_ids):
        """The maps carrying a node for any of these selector ids, as a queryset."""
        related_ids = CytoElement.objects.filter(
            group=CytoElement.NODES,
            selector_id__in=selector_ids,
        ).values_list('scape__id', flat=True)

        return self.get_queryset().filter(id__in=related_ids)


class CytoScape(models.Model):
    ALLOWED_INITIAL_CONTENT_TYPES = models.Q(app_label='quest_manager', model='quest') | \
                                    models.Q(app_label='badges', model='badge') | \
                                    models.Q(app_label='courses', model='rank')

    name = models.CharField(max_length=250)

    # initial_object = models.OneToOneField(Quest)

    # The initial object
    initial_content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE,
                                             limit_choices_to=ALLOWED_INITIAL_CONTENT_TYPES)
    initial_object_id = models.PositiveIntegerField(help_text="The id of the object for this content type. "
                                                              "You may need to look this up.  E.g. If the initial type "
                                                              "is a quest, then the quest's id goes here.")
    initial_content_object = GenericForeignKey('initial_content_type', 'initial_object_id')

    parent_scape = models.ForeignKey('self', blank=True, null=True,
                                     help_text="The map/scape preceding this one, so it can be linked back to",
                                     on_delete=models.CASCADE)
    is_the_primary_scape = models.BooleanField(default=False,
                                               help_text="There can only be one primary map/scape. Making this True "
                                                         "will change all other map/scapes will be set to False.")
    last_regeneration = models.DateTimeField(default=timezone.now)
    autobreak = models.BooleanField(default=True,
                                    help_text="Stop the map when reaching a quest with a ~ or a badge with a *."
                                              "If this is unchecked, the map is gonna be CRAZY!")
    elements_json = models.TextField(
        blank=True,
        null=True,
        help_text="A cache of the json representing all elements in this scape.  Updated when the map is recalculated.",
    )
    class_styles_json = models.TextField(
        blank=True,
        null=True,
        help_text="A cache of the json representing element-specific styles in this scape.  Updated when the map is recalculated.",
    )

    class Meta:
        unique_together = (('initial_content_type', 'initial_object_id'),)
        verbose_name = "Quest Map"
        ordering = ['name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # if this is the first scape, make it primary
        if CytoScape.objects.all().count() == 0:
            self.is_the_primary_scape = True
        # if setting this to primary, turn other primary to False
        elif self.is_the_primary_scape:
            try:
                current_primary_scape = CytoScape.objects.get(is_the_primary_scape=True)
                if self != current_primary_scape:
                    current_primary_scape.is_the_primary_scape = False
                    current_primary_scape.save()
            except CytoScape.DoesNotExist:
                pass
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('djcytoscape:quest_map', kwargs={'scape_id': self.id})

    objects = CytoScapeManager()

    class InitialObjectDoesNotExist(Exception):
        """The initial object for this does not exist, it may have been deleted"""

    def elements(self):
        elements = self.cytoelement_set.all()
        return elements.select_related('data_parent', 'data_source', 'data_target')

    def elements_dict(self):
        """Serialize this scape's nodes and edges into the dict cytoscape/dagre consumes.

        Nodes are emitted parents-before-children because cytoscape requires a compound parent
        to be defined before any child that references it, then in node-id order, which is the
        deterministic ordering issue #2012 asked for: dagre decides same-rank order by
        crossing-minimization rather than input order, but a stable input still keeps a map
        looking the same between generations.
        """
        nodes = list(self.elements().filter(group=CytoElement.NODES))
        edges = list(self.elements().filter(group=CytoElement.EDGES))

        # Parents (compound campaign nodes) before children, then deterministic node-id order (#2012).
        nodes.sort(key=lambda n: (n.data_parent_id is not None, n.id))
        edges.sort(key=lambda e: e.id)

        return {
            'nodes': [node.json_dict() for node in nodes],
            'edges': [edge.json_dict() for edge in edges],
        }

    def generate_elements_json(self):
        return json.dumps(self.elements_dict())

    def class_styles_list(self):
        ls = []
        for element in self.elements():
            if element.id_styles:
                ls.append(
                    element.get_selector_styles_json_dict("#" + str(element.id), element.id_styles)
                )
        return ls

    def generate_class_styles_json(self):
        return json.dumps(self.class_styles_list())

    def update_cache(self):
        self.elements_json = self.generate_elements_json()
        self.class_styles_json = self.generate_class_styles_json()
        self.save()

    @staticmethod
    def generate_label(obj):
        """Build the node label shown on the map for a mappable object.

        Supports the object types that can appear on a quest map: a Quest, a Badge, or a
        Rank (all of which have an ``xp`` attribute), and a Category (campaign). The label is
        ``"<prefix><name> (<xp/points>)"``: a Badge/Rank name is prefixed with ``"Badge: "`` /
        ``"Rank: "``, the name is truncated with an ellipsis past a max length that shrinks as
        the xp value grows, and the parenthetical suffix is the object's xp (a ``+`` marks
        student-enterable xp) or, for a Category, its total xp sum.

        :param obj: the Quest/Badge/Rank/Category the node represents.
        :return: the display label string for the node.
        """
        # set max label length in characters
        # object labels with large xp values require a shorter name length so all values when combined comply with max label length
        if hasattr(obj, 'xp'):
            max_len = 46 - len(str(obj.xp))
        else:
            max_len = 44

        post = ""
        pre = ""
        if type(obj) is Badge:
            pre = "Badge: "
        elif type(obj) is Rank:
            pre = "Rank: "

        title = pre + str(obj)
        # shorten the end
        if len(title) > max_len:
            title = title[:(max_len - 3)] + "..."  # + title[-int(l/2-2):]

        if hasattr(obj, 'xp'):
            if hasattr(obj, 'xp_can_be_entered_by_students') and obj.xp_can_be_entered_by_students:
                plus = "+"
            else:
                plus = ""
            post = f" ({str(obj.xp)}{plus})"
        # Every object placed on a map is a Quest, Badge, or Rank (all of which have an
        # ``xp`` attribute, handled above) or a Category, so this elif always matches when
        # reached; the implicit "neither" fall-through never happens in practice.
        elif type(obj) is Category:  # pragma: no branch
            post = f" ({str(obj.xp_sum())} XP)"

        # if hasattr(obj, 'max_repeats'): # stop trying to be fancy!
        #     if obj.max_repeats != 0:
        #         post += ' ⟲'

        return title + post

    def create_first_node(self, obj):
        """ Creates the first node from `obj`, then if this map has a parent, creates an aditiona node to link back to back to the parent scape/map.
        Returns the first node."""

        # the initial node in this map
        first_node, _ = self.create_node_from_object(obj, initial_node=True)

        if self.parent_scape:
            # the node to link to the parent map
            parent_node, _ = CytoElement.objects.get_or_create(
                scape=self,
                group=CytoElement.NODES,
                label=self.back_link_label(self.parent_scape),
                href=reverse('maps:quest_map', args=[self.parent_scape.id]),
                classes='link parent-map'
            )

            # link them together with an edge
            CytoElement.objects.get_or_create(
                scape=self,
                group=CytoElement.EDGES,
                data_source=parent_node,
                data_target=first_node,
            )

        return first_node

    @staticmethod
    def back_link_label(parent_scape):
        """The label of the node linking a map back to its parent map: the parent's name and
        " Quest Map".

        A map's name can be longer than a node's label allows (a quest's or badge's map is named
        for it, and a map named on the form can be longer still), so a name that doesn't fit is
        cut short with an ellipsis. Only the label is shortened: the node links to the parent
        map by its id.

        Args:
            parent_scape (CytoScape): the map linked back to.

        Returns:
            str: the label, no longer than `CytoElement.label` allows.
        """
        suffix = " Quest Map"
        max_length = CytoElement._meta.get_field('label').max_length
        name = parent_scape.name
        if len(name) + len(suffix) > max_length:
            name = name[:max_length - len(suffix) - 3] + "..."
        return name + suffix

    def create_node_from_object(self, obj, initial_node=False):
        """Get or create the node drawing `obj` on this map, and if it is a map transition, link
        it to the map that starts from it.

        A quest or badge marked "Map transition" (other than this map's own first node) ends this
        map: its node links to the map starting from it, and the object is added to
        `transition_objects` (which `calculate_nodes` sets up) so that `generate_transition_maps`
        can make that map once this one is drawn.

        Args:
            obj: the Quest, Badge or Rank to draw.
            initial_node (bool): True for the node this map starts from, which is never treated
                as a transition (it is where the previous map's transition leads).

        Returns:
            tuple[CytoElement, bool]: the node, and whether it was created (False if this map
            already had a node for `obj`).
        """
        # If node node doesn't exist already, create a new one

        # check for an icon
        if hasattr(obj, 'get_icon_url'):
            img_url = obj.get_icon_url()
        # Defensive fallback: every object that reaches map generation (Quest, Badge) defines
        # get_icon_url, so this branch is never taken in practice -- excluded from coverage.
        else:  # pragma: no cover
            img_url = "none"

        # check for map transition
        map_transition = False
        if hasattr(obj, 'map_transition'):
            map_transition = obj.map_transition

        new_node, created = CytoElement.objects.get_or_create(
            scape=self,
            group=CytoElement.NODES,
            selector_id=CytoElement.generate_selector_id(obj),
            label=self.generate_label(obj),
            defaults={
                      'id_styles': "'background-image': '" + img_url + "'",
                      'classes': type(obj).__name__,
                      'href': obj.get_absolute_url(),
                      'is_transition': map_transition,
                     }
        )

        # if this is a transition node (to a new map), format it and link it.
        if not initial_node and self.is_transition_node(new_node):
            new_node.convert_to_transition_node(obj, self)
            # A quest or badge marked "Map transition" leads to a map of its own, which
            # generate_transition_maps makes once this one is saved, if it doesn't exist yet.
            # A node that only ends the map by its label ('~' or '*') has no map made for it.
            if map_transition:
                self.transition_objects[new_node.selector_id] = obj

        return new_node, created

    def init_temp_campaign_list(self):
        """
        Create a new member variable `campaign_list` or clear it if it already exists
        """
        self.campaign_list = []

    def get_temp_campaign(self, campaign_id) -> TempCampaign:
        for campaign in self.campaign_list:
            if campaign.node_id == campaign_id:
                return campaign
        return None

    def add_to_campaign(self, obj, target_node, source_node):
        """
        Checks if obj is in a campaign, if so, gets or creates the campaign_node (Parent/compound node)
        and adds it as the parent (compound) node.  Also registers the target_node and source_node with the TempCampaign (for edges later)
        :param source_node: node representing the target_node's prereq
        :param obj: the django object currently being processed, represented by the target_node
        :param target_node: node of the reliant object, obj
        :return: campaign_node = None if obj isn't part of a campaign, otherwise = the campaign_node (i.e. parent_node)
        campaign_created = False if obj is in campaign, but the campaign was created by an earlier node
        """
        # If part of a campaign, create parent and add to "parent" node, i.e. compound node
        campaign_node = None
        campaign = None
        campaign_created = False

        # Check if the obj has a campaign attribute, currently only Quest objects have this, but obj could be a Badge or other prereq model
        if hasattr(obj, 'campaign') and obj.campaign is not None:
            campaign = obj.campaign

            # Create a node for this campaign (or get it if it already exists).
            # selector_id ties the compound node back to its Category, the same way quest and
            # badge nodes point at their objects, so a campaign node can be found from the
            # Category it draws.
            campaign_node, _ = CytoElement.objects.get_or_create(
                scape=self,
                group=CytoElement.NODES,
                label=CytoScape.generate_label(obj.campaign),
                classes="campaign",
                defaults={'selector_id': CytoElement.generate_selector_id(obj.campaign)},
            )

            # Add a parent (i.e. campaign) to the target node (to form a compound node)
            target_node.data_parent = campaign_node
            target_node.save()

            # TempCampaign utility for cleaning up the edges and making the resulting map look good, after the entire map is built
            # Whether this run has met the campaign yet, which is what the caller and the edge
            # cleanup both want to know. get_or_create reports whether it wrote the row, and the
            # two answers differ whenever the node is already in the table: campaign_list is
            # rebuilt per run, so it would hold nothing for that node and the add_node below
            # would be reached with None (#2656).
            temp_campaign = self.get_temp_campaign(campaign_node.id)  # not a Django model, so custom method
            campaign_created = temp_campaign is None
            if campaign_created:
                temp_campaign = TempCampaign(campaign_node.id)
                self.campaign_list.append(temp_campaign)

            # TODO: Nodes might be present multiple times through different source nodes?  check and combine
            temp_campaign.add_node(target_node.id, source_node.id)

        return campaign, campaign_node, campaign_created

    def fix_nonsequential_campaign_edges(self):
        """
        cyto dagre layout doesn't support compound/parent nodes, so for non-sequential/non-directed campaigns
        (i.e. all quests are available concurrently) we need to:
         1. add invisible edges joining the quests
         2. remove edges between common prereqs and quests
         3. add edges between common prereqs and campaign/compound/parent node
         4. add invisible edge (for structure) from prereqs to first node
         5. (deprecated) remove edges between quests and common reliants
         6. (deprecated) add edges between campaign/compound/parent node and common reliants
         7. (deprecated) add invisible edge (for structure) from last node to common reliants
         8. add invisible edge (for structure) from last node to campaign reliants
        """

        for campaign in self.campaign_list:

            last_node = campaign.get_last_node()

            common_prereq_ids = campaign.get_common_prereq_node_ids()
            if common_prereq_ids:  # then non-sequential campaign

                # 1. add invisible edges joining the quests
                for current_node in campaign.nodes:
                    next_node = campaign.get_next_node(current_node)
                    if next_node:
                        CytoElement.objects.get_or_create(
                            scape=self,
                            group=CytoElement.EDGES,
                            data_source_id=current_node.id,
                            data_target_id=next_node.id,
                            defaults={'classes': 'hidden', },
                        )

                first_node = campaign.get_first_node()
                for prereq_node_id in common_prereq_ids:

                    # 2. remove edges between common prereqs and quests
                    for quest_node in campaign.nodes:
                        # we already know all quests have this prereq node in common, so the edges should all exist
                        # unless quest has internal prereq...
                        if prereq_node_id in quest_node.prereq_node_ids:
                            edge_node = get_object_or_404(CytoElement,
                                                          data_source_id=prereq_node_id,
                                                          data_target_id=quest_node.id)
                            edge_node.delete()

                    # 3. add edges between common prereqs and campaign/compound/parent node
                    CytoElement.objects.get_or_create(
                        scape=self,
                        group=CytoElement.EDGES,
                        data_source_id=prereq_node_id,
                        data_target_id=campaign.node_id,
                        # defaults={'attribute': value},
                    )

                    # 4. add invisible edge (for structure) from prereqs to first node
                    CytoElement.objects.get_or_create(
                        scape=self,
                        group=CytoElement.EDGES,
                        data_source_id=prereq_node_id,
                        data_target_id=first_node.id,
                        defaults={'classes': 'hidden', }
                    )

                # TODO this should no longer be required now that Campaigns can be set as prerequisites
                # TODO but will break old maps / prereq setups if removed
                reliant_node_ids = campaign.get_common_reliant_node_ids()
                if reliant_node_ids:
                    for reliant_node_id in reliant_node_ids:

                        # 5 remove edges between quests and common reliants
                        for quest_node in campaign.nodes:
                            # we already know all quests have this reliant node in common, so the edges should all exist
                            # unless it has an internal reliant (a common reliant can be shared by the campaign
                            # via has_internal_reliant() even for a member that doesn't directly hold it), in
                            # which case there is no direct edge to remove.
                            if reliant_node_id in quest_node.reliant_node_ids:  # pragma: no branch
                                edge_node = get_object_or_404(CytoElement,
                                                              data_source_id=quest_node.id,
                                                              data_target_id=reliant_node_id)
                                edge_node.delete()

                        # 6. add edges between campaign/compound/parent node and common reliants
                        CytoElement.objects.get_or_create(
                            scape=self,
                            group=CytoElement.EDGES,
                            data_source_id=campaign.node_id,
                            data_target_id=reliant_node_id,
                            # defaults={'attribute': value},
                        )

                        # 7. add invisible edge (for structure) from last node to reliants
                        CytoElement.objects.get_or_create(
                            scape=self,
                            group=CytoElement.EDGES,
                            data_source_id=last_node.id,
                            data_target_id=reliant_node_id,
                            defaults={'classes': 'hidden', }
                            # defaults={'attribute': value},
                        )

            # 8. add invisible edge (for structure) from last node to campaign reliants
            # TODO actually add nodes to the campaign_reliant_nodes_ids list!!!!
            for reliant_node_id in campaign.campaign_reliant_node_ids:
                CytoElement.objects.get_or_create(
                    scape=self,
                    group=CytoElement.EDGES,
                    data_source_id=last_node.id,
                    data_target_id=reliant_node_id,
                    defaults={'classes': 'hidden', }
                    # defaults={'attribute': value},
                )

    def find_reliant_objects_and_add_target_nodes(self, source_obj, source_node: CytoElement):
        """ Recursivly connect nodes together with edges.  Starts at the top and works down through all objects
        that rely on the source_obj as a prerequisite.

        source_obj: the current django object being processed (could be any mappable prerequisite, such as a Quest, Badge, or Campaign)
        source_node: the cytoscape node representing the source_obj

        Other names:
        parent node is confusing, but refers to the compound nodes that group other nodes together (i.e. campaigns)
        variables with names such as data_parent, parent_node, etc, are Campaigns that a quest might be in.
        In graph terms these are called parent nodes or compound nodes

        target_nodes are nodes created from reliant objects (objects that rely on the source_obj as a prerequisite)
        """
        reliant_objects = source_obj.get_reliant_objects(exclude_NOT=True, sort=True)

        for obj in reliant_objects:
            # source_node
            #  > reliant obj1 (target node 1)
            #  > reliant obj2 (target node 2)
            #  > ...

            # create or get the node represented by the reliant object
            target_node, node_created = self.create_node_from_object(obj)

            # if source node is in a compound node (has a parent / campaign), add target_node as a reliant in the temp_campaign
            if source_node.data_parent:
                temp_campaign: TempCampaign = self.get_temp_campaign(source_node.data_parent.id)
                temp_campaign.add_reliant(source_node.id, target_node.id)

            # if the source node is ITSELF a campaign (parent of a compound node)
            if source_node.is_parent():
                temp_campaign: TempCampaign = self.get_temp_campaign(source_node.id)
                temp_campaign.add_campaign_reliant(target_node.id)

            # add new_node to a campaign/compound/parent, if required
            campaign_obj, campaign_node, campaign_node_created = self.add_to_campaign(obj, target_node, source_node)

            # If this is the first time this campaign has been encountered, then check if IT has any reliant objects
            if campaign_node_created:
                self.find_reliant_objects_and_add_target_nodes(campaign_obj, campaign_node)
                # these nodes need to be added to the temp_campaigncampaign_reliant_node_ids for later cleanup

            # add a class to alternate prerequisites edges so they can be styled differently if desired
            if obj.has_or_prereq() or obj.has_inverted_prereq():
                # add "alternate" class
                defaults = {'classes': 'complicated-prereqs'}
            else:
                defaults = {}

            # TODO: should add number of times prereq is required, similar to repeat edges below
            CytoElement.objects.get_or_create(
                scape=self,
                group=CytoElement.EDGES,
                data_source=source_node,
                data_target=target_node,
                defaults=defaults,
            )

            # If repeatable, also add circular edge
            if hasattr(obj, 'max_repeats'):
                if obj.max_repeats != 0:
                    if obj.max_repeats < 0:
                        label = '∞'
                    else:
                        label = 'x' + str(obj.max_repeats)

                    CytoElement.objects.get_or_create(
                        scape=self,
                        group=CytoElement.EDGES,
                        data_source=target_node,
                        data_target=target_node,
                        defaults={
                            'label': label,
                            'classes': 'repeat-edge',
                        },
                    )

            # recursive, continue adding if this is a new node, and not a closing node
            if node_created and not self.is_transition_node(target_node):
                self.find_reliant_objects_and_add_target_nodes(obj, target_node)

    def is_transition_node(self, node: CytoElement):
        """ A transition node represents an obj.map_transition attribute set to True (saved in node.is_transition_)
        DEPRECATED: Also return True if node.label begins with the tilde '~' or contains an astrix '*'
        But only do this if autobreaking is turned on
        """
        if self.autobreak:
            if node.is_transition:
                return True
            else:
                return node.label[0] == "~" or "*" in node.label
        else:
            return False

    @staticmethod
    def generate_map(initial_object, name, parent_scape=None, autobreak=True):
        """Create a map starting from `initial_object` and draw it, then make the maps its map
        transitions lead to (`generate_transition_maps`).

        Args:
            initial_object: the Quest, Badge or Rank the map starts from.
            name (str): the map's name.
            parent_scape (CytoScape): the map this one links back to, if any.
            autobreak (bool): whether a map transition ends the map (see `is_transition_node`).

        Returns:
            CytoScape: the new map.
        """
        scape = CytoScape(
            name=name,
            initial_content_object=initial_object,
            parent_scape=parent_scape,
            autobreak=autobreak,
        )
        scape.save()
        scape.calculate_nodes()
        scape.generate_transition_maps()
        return scape

    def generate_transition_maps(self):
        """Generate the map each of this map's map transitions links to, where it doesn't exist yet.

        A quest or badge marked "Map transition" ends this map and links to a map that starts
        from it (`CytoElement.convert_to_transition_node`). That map is made here, named for the
        object and with this map as its parent, so a teacher marking a transition doesn't have
        to make it by hand, and a student following the link finds a map rather than a 404. A
        transition whose map exists keeps it as it is. Each new map makes its own transitions'
        maps in turn, and a transition already having a map stops the chain, so it ends.

        Run after this map's nodes are calculated (`calculate_nodes` lists the transitions) and
        saved: generating a map takes a while, and doing it inside the regeneration's
        transaction would hold this map's row (see `regenerate`) for all of it.

        Each new map is made and saved in a transaction of its own (`generate_transition_map`),
        and only then makes its own transitions' maps. So a transaction holds no more than the
        one map it is making: two recalculations making maps for each other's transitions
        never wait on each other's unsaved maps. A map the database or the model's validation
        refuses is logged and skips just that map, so it doesn't stop this map's recalculation,
        or a batch of them (`regenerate_all_maps`), with this map already saved.
        """
        for selector_id, obj in getattr(self, 'transition_objects', {}).items():
            try:
                new_map = self.generate_transition_map(selector_id, obj)
            except (DatabaseError, ValidationError):
                logger.exception("Could not generate the map for the map transition %s on map %s", obj, self.pk)
                continue
            if new_map is not None:
                new_map.generate_transition_maps()

    def generate_transition_map(self, selector_id, obj):
        """Make and save the map that starts from `obj`, a map transition on this map, if this
        map still links to it and the map doesn't exist yet.

        `calculate_nodes` found the transition, but this map may have been recalculated since,
        without it (the object no longer marked "Map transition"). So the check is made against
        this map as saved, holding its row (as `regenerate` does) so that no recalculation of it
        is saved while the new map is made.

        Once the new map is saved, a rebuild of it is queued, as saving a quest on it would. A
        quest saved while the new map was being drawn found no saved map drawing it to queue a
        rebuild of, so without this the map would keep the quest as it was until something
        else rebuilt it. The map is saved by then, so failing to queue the rebuild (the broker
        down, say) is logged rather than stopping the generation (`on_commit`'s `robust`).

        Args:
            selector_id (str): the transition's node on this map (`CytoElement.selector_id`).
            obj: the Quest or Badge the transition is for.

        Returns:
            CytoScape: the new map, or None if none was made.

        Raises:
            DatabaseError: if the database refuses the new map for a reason other than it
                existing already.
            ValidationError: if the new map fails the model's validation.
        """
        ct = ContentType.objects.get_for_model(obj)
        if CytoScape.objects.filter(initial_content_type=ct, initial_object_id=obj.pk).exists():
            return None
        try:
            # A savepoint, so a refusal below leaves any transaction around this intact.
            with transaction.atomic():
                # A map deleted since it was drawn has no row to hold and no nodes left.
                held = CytoScape.objects.select_for_update().filter(pk=self.pk).exists()
                if not held or not self.cytoelement_set.filter(selector_id=selector_id, is_transition=True).exists():
                    return None
                new_map = CytoScape(name=str(obj), initial_content_object=obj, parent_scape=self)
                # The one-map-per-object rule is checked above and held by the database, which
                # also refuses a map made concurrently (the IntegrityError below).
                new_map.full_clean(validate_unique=False)
                new_map.save()
                new_map.calculate_nodes()
        except IntegrityError:
            # Another map's recalculation made this one since the check above, and the
            # one-map-per-object rule (Meta.unique_together) refused a second: it exists.
            return None
        transaction.on_commit(new_map.queue_rebuild, robust=True)
        return new_map

    def queue_rebuild(self):
        """Queue a regeneration of this map, as saving a quest on it would, if maps update
        themselves on this deck (`SiteConfig.map_auto_update`)."""
        # Imported here: the tasks module imports this one.
        from djcytoscape.tasks import queue_regeneration

        if SiteConfig.get().map_auto_update:
            queue_regeneration([self.pk])

    def calculate_nodes(self,):
        """Draw this map: create its nodes and edges, starting from its initial object and
        following what each object leads to, then save it with its cached JSON.

        Also sets up `transition_objects`, the map transitions met on the way (filled by
        `create_node_from_object`), which `generate_transition_maps` makes maps for once this
        map is saved.
        """
        # The map transitions met on the way, for generate_transition_maps
        self.transition_objects = {}

        # Create the starting node from the initial quest, and a link back to the parent map if there is one
        first_node = self.create_first_node(self.initial_content_object)

        # Temp campaign list used to track funky edges required for compound nodes to display properly with dagre
        self.init_temp_campaign_list()

        # Add nodes reliant on the first_node, this is recursive and will generate all nodes until endpoints reached
        # Endpoints... not sure yet, but probably quests starting with '~' tilde character, or add a new field?
        self.find_reliant_objects_and_add_target_nodes(self.initial_content_object, first_node)

        # Add those funky edges for proper display of compound (parent) nodes in cyto dagre layout
        self.fix_nonsequential_campaign_edges()
        self.last_regeneration = timezone.now()
        self.update_cache()
        self.save()

    def regenerate(self, on_lock_acquired=None):
        """Rebuild this map's elements from the objects it maps.

        Args:
            on_lock_acquired: optional callable, run once this map's row is held and
                immediately before the rebuild reads anything. `regenerate_map` releases
                its claim on the map there (djcytoscape/tasks.py): up to that moment the
                rebuild has read nothing it keeps, so it still covers every save made
                while it waited for the row, and past it, it does not.

        Raises:
            InitialObjectDoesNotExist: if the object the map starts from is gone, in which
                case the map deletes itself, since it has nothing left to draw.
        """
        try:
            with transaction.atomic():
                # One regeneration of a map at a time. Saving any Quest, Badge, Rank or Prereq
                # queues regenerate_map for each related map (djcytoscape/signals.py), so editing a
                # single quest can put several tasks on the same map. Each of them starts by
                # deleting the elements the others are midway through building on, and the loser
                # either meets a campaign node it did not create or writes an edge to a node that
                # has just been deleted (#2656). Taking the map's own row makes the second task
                # wait for the first and then rebuild from a settled starting point.
                #
                # Holding it for the whole rebuild is also what keeps the map readable throughout:
                # the delete and the nodes replacing it land together, so nobody loading the page
                # meets the empty gap between them.
                CytoScape.objects.select_for_update().get(pk=self.pk)

                # Load this map, and the object it starts from, again now that the row is
                # ours. Waiting for it can take as long as the whole rebuild ahead of it, and
                # every save made during that wait is collapsed into this rebuild rather than
                # given one of its own (djcytoscape/tasks.py), so building from what was read
                # before the wait would publish a map missing them with nothing queued to
                # correct it. refresh_from_db clears the cached initial_content_object too,
                # which is the one calculate_nodes builds the map's first node from.
                self.refresh_from_db()

                if on_lock_acquired is not None:
                    on_lock_acquired()

                if self.initial_content_object is None:
                    raise self.InitialObjectDoesNotExist

                # Delete existing nodes
                CytoElement.objects.all_for_scape(self).delete()
                self.calculate_nodes()
        except self.InitialObjectDoesNotExist:
            # Out here rather than inside the block above: raising rolls that block back,
            # so a delete made in it would be undone along with everything else.
            self.delete()
            raise

        self.generate_transition_maps()
