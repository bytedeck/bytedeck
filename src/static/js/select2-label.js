/* Clicking a searchable (Select2) dropdown's label opens the dropdown (#3030).
 *
 * Select2 hides the <select> it replaces and draws its own box over it, but the field's label
 * still names the hidden <select> (for="id_..."). Clicking the label focuses that <select>, and
 * in Chrome and Edge on Windows its own plain list then opens in the corner of the field, in
 * place of the searchable dropdown. So a click on such a label opens the Select2 dropdown, as a
 * click on its box does, and the browser's own handling of the click is skipped. Labels of other
 * fields are left to the browser.
 *
 * Delegated from the document, so it covers dropdowns drawn after the page loads as well.
 */
$(document).on('click', 'label[for]', function (event) {
    // by id, so an id with characters a selector would need escaped still matches
    var select = document.getElementById(this.htmlFor);
    if (select && $(select).hasClass('select2-hidden-accessible')) {
        event.preventDefault();
        $(select).select2('open');
    }
});
