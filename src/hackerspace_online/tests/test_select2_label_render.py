"""Tests that clicking a searchable dropdown's label opens the dropdown (#3030).

Select2 hides the <select> it replaces and draws its own box over it, but the field's label still
names the hidden <select> (for="id_..."). Clicking the label focuses that <select>, and in Chrome
and Edge on Windows its own plain list then opens in the corner of the field, in place of the
searchable dropdown. static/js/select2-label.js, loaded on every page by base.html, opens the
Select2 dropdown instead.

The page is the badge grant form, rendered by the app through the test client, whose student and
badge fields are Select2 dropdowns. Headless Chromium opens it with the app's own static files and
every other request is refused. Headless Chromium draws no native list to look for, so the tests
check what the click did: which element has the focus, and whether the Select2 dropdown is open.
They skip cleanly unless Playwright and a Chromium build are both available, like the other render
tests (e.g. bytedeck_summernote/tests/test_codeview_render.py).
"""

import glob
import os
from unittest import skipUnless
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.urls import reverse

from model_bakery import baker

from hackerspace_online.tests.utils import ByteDeckTenantTestCase

try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except ImportError:  # pragma: no cover (Playwright is in requirements; this guards an install without it)
    HAS_PLAYWRIGHT = False

User = get_user_model()

#: Where the rendered page pretends to live, so its root-relative links resolve.
PAGE_ORIGIN = "http://deck.test"


def _find_chromium():
    """Return the path to a pre-installed Chromium/headless-shell binary, or None if there is none.

    Playwright pins an exact build directory, so rather than let it download one (disabled in this
    environment) we resolve whatever build is already on disk under PLAYWRIGHT_BROWSERS_PATH.
    """
    root = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/opt/pw-browsers")
    for pattern in ("chromium-*/chrome-linux/chrome", "chromium_headless_shell-*/chrome-linux/headless_shell"):
        hits = sorted(glob.glob(os.path.join(root, pattern)))
        if hits:
            return hits[-1]
    return None  # pragma: no cover (only on a machine with Playwright but no browser build)


_CHROMIUM = _find_chromium() if HAS_PLAYWRIGHT else None


@skipUnless(HAS_PLAYWRIGHT and _CHROMIUM, "Playwright and a Chromium build are required")
class Select2LabelRenderTest(ByteDeckTenantTestCase):
    """Clicking a Select2 field's label opens its searchable dropdown, not the hidden <select>."""

    def setUp(self):
        """Render the form granting a badge to a student as a teacher sees it, and open it in
        headless Chromium.

        Playwright's sync API runs an event loop, and Django refuses database access while one
        is running, so the browser starts only once the page is rendered, and is stopped by a
        cleanup, which runs before the test's transaction is rolled back.
        """
        teacher = User.objects.create_user('select2_label_teacher', is_staff=True)
        student = User.objects.create_user('select2_label_student')
        badge = baker.make('badges.Badge', name='Label badge')

        self.client.force_login(teacher)
        response = self.client.get(reverse('badges:grant', kwargs={'badge_id': badge.id, 'user_id': student.id}))
        self.assertEqual(response.status_code, 200)
        self.html = response.content.decode()

        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        browser = playwright.chromium.launch(executable_path=_CHROMIUM)
        self.addCleanup(browser.close)
        self.page = browser.new_page()
        self.page_errors = []
        self.page.on('pageerror', lambda error: self.page_errors.append(str(error)))
        self.page.route("**/*", self._serve)

        self.page.goto(f"{PAGE_ORIGIN}/grant/")
        self.page.locator('#id_badge + .select2-container').wait_for(timeout=5000)

    def _serve(self, route, request):
        """Answer the page's requests: the rendered page, and the app's static files from disk.
        Anything else is refused.

        Args:
            route (playwright.sync_api.Route): the intercepted request's route, answered here.
            request (playwright.sync_api.Request): the request it intercepted.
        """
        url = urlparse(request.url)
        if url.path == '/grant/':
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=self.html)
        elif url.path.startswith(settings.STATIC_URL) and finders.find(url.path[len(settings.STATIC_URL):]):
            route.fulfill(path=finders.find(url.path[len(settings.STATIC_URL):]))
        else:
            route.abort()

    def _focused_id(self):
        """Return the id of the element that has the focus, or '' if it has none.

        Returns:
            str: document.activeElement's id.
        """
        return self.page.evaluate("() => document.activeElement.id")

    def _watch_focus(self, select_id):
        """Start recording whether the hidden <select> with this id is ever given the focus.

        Select2 passes the focus from its <select> straight on to its own box, so by the time the
        click is over the <select> no longer has it; a listener catches it arriving at all, which
        is the moment the browser can open the <select>'s own list.

        Args:
            select_id (str): the id of the <select> to watch.
        """
        self.page.evaluate("""(id) => {
            window.selectFocused = false;
            document.getElementById(id).addEventListener('focus', () => { window.selectFocused = true; });
        }""", select_id)

    def _select_was_focused(self):
        """Return whether the <select> passed to _watch_focus has been given the focus since.

        Returns:
            bool: True if it was focused.
        """
        return self.page.evaluate("() => window.selectFocused")

    def test_label_click__opens_the_select2_dropdown(self):
        """Clicking the Badge label opens the badge field's searchable dropdown, and leaves the
        hidden <select> it draws over without the focus, so the browser has no list of its own to
        open."""
        self._watch_focus('id_badge')

        self.page.click('label[for="id_badge"]')

        self.assertFalse(self._select_was_focused())
        self.page.locator('.select2-container--open .select2-search__field').wait_for(timeout=2000)
        # the badge field's own box is the one open, not the student field's
        self.assertEqual(self.page.locator('#id_badge + .select2-container--open').count(), 1)
        self.assertEqual(self.page.locator('#id_user + .select2-container--open').count(), 0)
        self.assertEqual(self.page_errors, [])

    def test_label_click__opens_the_dropdown_of_the_field_it_names(self):
        """Each label opens its own field's dropdown: the Student label opens the student field's,
        whose choices are the students."""
        self._watch_focus('id_user')

        self.page.click('label[for="id_user"]')

        self.assertFalse(self._select_was_focused())
        results = self.page.locator('.select2-container--open .select2-results')
        results.wait_for(timeout=2000)
        self.assertIn('select2_label_student', results.inner_text())

    def test_label_click__leaves_other_labels_alone(self):
        """A label whose field isn't a Select2 dropdown still focuses its field as browsers do."""
        self.page.evaluate("""() => {
            const input = document.createElement('input');
            input.id = 'plain_field';
            const label = document.createElement('label');
            label.htmlFor = 'plain_field';
            label.textContent = 'Plain field';
            document.getElementById('main-container').append(label, input);
        }""")

        self.page.click('label[for="plain_field"]')

        self.assertEqual(self._focused_id(), 'plain_field')
        self.assertEqual(self.page.locator('.select2-container--open').count(), 0)
