from django.contrib.contenttypes.models import ContentType

from queryset_sequence import QuerySetSequence

from django.contrib.auth import get_user_model
from model_bakery import baker

from djcytoscape.forms import GenerateQuestMapForm
from djcytoscape.models import CytoScape
from hackerspace_online.tests.utils import ByteDeckTenantTestCase


class CytoscapeGFKChoiceFieldTest(ByteDeckTenantTestCase):

    def test_queryset__matches_allowed_initial_content_types(self):
        """The field's queryset models match CytoScape.ALLOWED_INITIAL_CONTENT_TYPES."""
        from djcytoscape.forms import CytoscapeGFKChoiceField

        dynamically_loaded_models = [
            ct.model_class() for ct in ContentType.objects.filter(CytoScape.ALLOWED_INITIAL_CONTENT_TYPES)]

        f = CytoscapeGFKChoiceField()

        self.assertEqual(dynamically_loaded_models, [qs.model for qs in f.queryset.get_querysets()])

    def test_overridden_querysetsequence__excludes_in_use_initial_objects(self):
        """overridden_querysetsequence excludes objects already used as a map's initial object."""
        from djcytoscape.forms import CytoscapeGFKChoiceField

        dynamically_loaded_models = [
            ct.model_class() for ct in ContentType.objects.filter(CytoScape.ALLOWED_INITIAL_CONTENT_TYPES)]

        f = CytoscapeGFKChoiceField()

        # default QuerySetSequence includes all objects
        querysetsequence = QuerySetSequence(*[x.objects.all() for x in dynamically_loaded_models])

        # get first object of first allowed initial content types and use it as "initial_object"
        content_type = ContentType.objects.filter(CytoScape.ALLOWED_INITIAL_CONTENT_TYPES).first()
        initial_object = content_type.model_class().objects.first()

        # initial_object is *not* in use, should be *included* in querysetsequence
        self.assertIn(initial_object, [
            o for qs in f.overridden_querysetsequence(querysetsequence).get_querysets() for o in qs])

        # generate new map using "initial_object" object
        CytoScape.generate_map(initial_object, "test")

        # initial_object is *already* in use, should be *excluded* from querysetsequence
        self.assertNotIn(initial_object, [
            o for qs in f.overridden_querysetsequence(querysetsequence).get_querysets() for o in qs])


class GFKSelect2WidgetSelectedChoiceTest(ByteDeckTenantTestCase):
    """What the Initial Object dropdown draws for its selected value."""

    def test_filter_choices_to_render__draws_only_objects_the_field_offers(self):
        """A selected value is drawn, with its label, only if it names an object among the field's
        own choices. One naming another model, a content type that doesn't exist, or a value not
        shaped like ``ctype-pk`` is left out rather than looked up or failing."""
        quest = baker.make('quest_manager.Quest', name='A quest to start from')
        user = get_user_model().objects.create_user('someone_else')
        quest_ct = ContentType.objects.get_for_model(quest).id
        user_ct = ContentType.objects.get_for_model(user).id
        widget = GenerateQuestMapForm().fields['initial_content_object'].widget

        widget.filter_choices_to_render([
            f'{quest_ct}-{quest.id}',
            f'{user_ct}-{user.id}',
            '999999-1',
            'not-a-choice',
            f'{quest_ct}-abc',
        ])

        self.assertEqual(widget.choices, [(f'{quest_ct}-{quest.id}', 'A quest to start from')])

