# AMO data collection declaration

What the extension declares in `browser_specific_settings.gecko.data_collection_permissions`,
and why. Design §10.

## The rule that decides it

AMO counts as "transmission" any data "collected, used, transferred, shared, or handled outside
of the add-on or the local browser", and: "If the add-on uses native messaging, the Add-on
Policies (including those related to user consent and control) apply to any data sent to the
native application as well." ([Add-on Policies §6][policies])

The extension sends the user's messages and API key to the helper, and the helper sends page
content, URLs and what the agent types to the AI provider. So everything the agent can send to a
provider is declared, even though the extension itself never reads a page.

## Manifest

```json
"browser_specific_settings": {
  "gecko": {
    "id": "<fixed extension id, also in the helper's allowed_extensions>",
    "strict_min_version": "140.0",
    "data_collection_permissions": {
      "required": [
        "websiteContent",
        "browsingActivity",
        "websiteActivity",
        "personallyIdentifyingInfo",
        "financialAndPaymentInfo",
        "authenticationInfo",
        "personalCommunications"
      ]
    }
  }
}
```

All of them are `required`: the agent can't work without sending pages to the model, so there
is nothing to opt out of short of not using it. No `optional` list.

`strict_min_version` must be at least 140: desktop Firefox supports
`data_collection_permissions` from 140 ([MDN][mdn]). The spike manifests still say 128.

AMO requires this key for every new extension submitted since 3 November 2025 ([MDN][mdn]).

## Each value

Category names and definitions are from the Extension Workshop article ([consent][consent]) and
[MDN][mdn], checked 2026-12-06.

| Value | Install prompt label | Why zenpilot declares it |
|---|---|---|
| `websiteContent` | Website content | The agent reads page text and takes screenshots, and both go to the model. Includes request and response info, which the effect gate reads to show the user. |
| `browsingActivity` | Browsing activity | URLs and titles of the tabs it works in go to the model. |
| `websiteActivity` | Website activity | Its clicks and typing in pages are reported to the model step by step. |
| `personallyIdentifyingInfo` | Personally identifying information | Typical tasks fill names, emails, addresses and CVs into forms. |
| `financialAndPaymentInfo` | Financial and payment information | Carts, order pages and checkout forms can show it to the model. |
| `authenticationInfo` | Authentication information | The user's AI provider API key passes from the extension to the helper (stored in the keychain, sent only to that provider). It also covers usernames on pages the agent reads. **The category exists**: the open question in design §10 and "Open questions" 2 is answered. |
| `personalCommunications` | Personal communications | The chat itself is a chat message sent to a third party, and tasks on mail or social sites put messages in front of the model. |

## Considered, not declared

| Value | Why not |
|---|---|
| `healthInfo` | Not a purpose of the product. A page the user points it at could contain some; **owner's call** whether to add it to be safe. |
| `locationInfo` | zenpilot never asks for or sends location. |
| `searchTerms` | The extension provides no search and intercepts none (§6.1.1). The agent may type a query into a site's search box as part of a task, which is covered by `websiteActivity`. **Owner's call**, low risk either way. |
| `bookmarksInfo` | No bookmarks permission, never read. |
| `technicalAndInteraction` | No telemetry, crash reports or usage stats. The beta asks people instead. |

## Consent

Implicit consent ([policies §6.2.2.2][policies]) doesn't fit: a task runs many model calls in
the background after one click. Declaring the types as `required` uses Firefox's built-in
consent at install, which satisfies §6.2. The first-run screen repeats it in plain words (acts in
your logged-in profile, pages go to the provider you pick).

## Other policy points to keep true

- §6.1.2: send nothing beyond what a task needs. No analytics, no update ping from the
  extension.
- §6.3.1: "Leaking local or user-specific information to websites or other applications (e.g.
  through native messaging) is prohibited." The helper is the extension's own companion and only
  forwards to the provider the user picked; say so in the reviewer notes.
- §4: no remote code (see [reviewer-notes.md](reviewer-notes.md)).

## Sources

- [policies]: Firefox Add-on Policies, sections 4 and 6,
  https://extensionworkshop.com/documentation/publish/add-on-policies/
- [consent]: Firefox built-in consent for data collection and transmission,
  https://extensionworkshop.com/documentation/develop/firefox-builtin-data-consent/
- [mdn]: MDN, `browser_specific_settings` (`data_collection_permissions`; page last modified
  2026-10-30),
  https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/manifest.json/browser_specific_settings

[policies]: https://extensionworkshop.com/documentation/publish/add-on-policies/
[consent]: https://extensionworkshop.com/documentation/develop/firefox-builtin-data-consent/
[mdn]: https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/manifest.json/browser_specific_settings
