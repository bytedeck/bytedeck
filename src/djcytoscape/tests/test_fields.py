from django.contrib.contenttypes.models import ContentType

from queryset_sequence import QuerySetSequence

from django.contrib.auth import get_user_model
from model_bakery import baker

from djcytoscape.forms import GenerateQuestMapForm, QuestMapForm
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



class QuestMapFormInitialObjectTest(ByteDeckTenantTestCase):
    """The Initial Object of the form editing a map."""

    def setUp(self):
        """A map starting from a quest, and another map starting from another quest."""
        self.quest = baker.make('quest_manager.Quest', name='Where this map starts')
        self.scape = CytoScape.generate_map(self.quest, 'This map')
        self.other_quest = baker.make('quest_manager.Quest', name='Where another map starts')
        CytoScape.generate_map(self.other_quest, 'Another map')
        self.quest_ct = ContentType.objects.get_for_model(self.quest).id

    def _data(self, initial_object):
        """Form data editing the map, with initial_object as its Initial Object."""
        return {'name': 'This map', 'initial_content_object': f'{self.quest_ct}-{initial_object.id}', 'autobreak': True}

    def test_QuestMapForm__shows_the_maps_own_initial_object(self):
        """The map's own Initial Object is drawn as the dropdown's selected option, although the
        field leaves out every object a map already starts from."""
        rendered = str(QuestMapForm(instance=self.scape)['initial_content_object'])

        self.assertInHTML(
            f'<option value="{self.quest_ct}-{self.quest.id}" selected>Where this map starts</option>', rendered,
        )

    def test_QuestMapForm__accepts_the_maps_own_initial_object_unchanged(self):
        """The map can be saved with its Initial Object as it is."""
        form = QuestMapForm(data=self._data(self.quest), instance=self.scape)

        self.assertTrue(form.is_valid(), form.errors)

    def test_QuestMapForm__refuses_another_maps_initial_object(self):
        """An object another map starts from is still not offered."""
        form = QuestMapForm(data=self._data(self.other_quest), instance=self.scape)

        self.assertFalse(form.is_valid())
        self.assertIn('initial_content_object', form.errors)
