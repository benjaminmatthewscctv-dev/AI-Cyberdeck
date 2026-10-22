"""Build guardian/guardian/guardian_features/data/exposure_catalog.json (Part 7 "My exposure").

Every candidate's remediation page (its opt-out page, or its own url when it has no separate opt-out page) and
every extra link is fetched once here — HEAD, then GET when HEAD is not answered, redirects followed, 10 s — with
an honest User-Agent. Only pages that answer 2xx/3xx are kept; the final URL and the date checked are recorded.
A page that answers 403/404/5xx or does not answer is dropped and listed under "dropped" with the reason, so the
owner can see it and add it back through POST /api/admin/exposure/catalog if the page works in a browser
(people-search sites often block anything that is not a browser; Guardian never works around that).

    E:\\Guardian\\sentinel\\venv\\Scripts\\python.exe tools\\build_exposure_catalog.py          (needs the network)
    E:\\Guardian\\sentinel\\venv\\Scripts\\python.exe tools\\build_exposure_catalog.py --privacy
        Part 7B only: keep the Part 7 entries as bundled, and (re)read each broker's privacy page for privacy_email,
        add form_fields / requires / typical_days, drop brokers whose domain now shows a court-transfer notice, and
        check the statewide / national opt-outs (kind "optout", California DROP verified on cppa.ca.gov).

Sources: each tool's own site; entries marked "ariacodez.ai guide" follow the owner's OSINT tutorial
(ariacodez.ai/resources) for which sites to list, in which order, and the steps.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "guardian" / "guardian" / "guardian_features" / "data" / "exposure_catalog.json"
UA = "GuardianExposureCheck/1.0 (personal self-check; catalog link check)"
HEADERS = {"user-agent": UA, "accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8", "accept-language": "en-US,en;q=0.8"}
# A redirect to a different page must still look like the page we meant (a help centre that moved an article to
# its home page, or to an unrelated article, is not the deletion / opt-out page): the final URL or its <title>
# must carry one of these words. Applied to broker opt-outs and account-deletion pages.
RELEVANT = re.compile(r"delet|clos|deactivat|remov|opt-?out|suppress|privacy|control|cancel", re.I)
RELEVANT_DELETE = re.compile(r"delet|clos|deactivat|remov", re.I)   # account-deletion pages: stricter
GUIDE = "ariacodez.ai guide"

BROKER_STEPS = [  # the guide's six steps, in plain words
    "Open the search link and look for your name.",
    "Find your own listing (check the age, the town and the relatives to be sure it is you).",
    "Open the site's opt-out page.",
    "Have your email ready: most sites send a confirmation link you must click.",
    "Paste the web address of your listing into the opt-out form and send it.",
    "Come back here and mark it 'Requested'. Guardian reminds you to check again in 90 days, because these sites often add people back.",
]


def broker(id, name, home, optout, template=None, needs=("name", "city", "state"), extra=None, guide=False, alt=()):
    steps = list(BROKER_STEPS)
    if extra:
        steps.insert(3, extra)
    return {"id": id, "name": name, "kind": "broker", "url": home, "search_url_template": template, "optout_url": optout,
            "optout_alternatives": list(alt), "steps": steps, "needs": list(needs), "automated": False,
            "source": f"{GUIDE}; {home}" if guide else home}


def page(id, name, kind, url, steps, needs=(), source=None, guide=False, links=(), template=None, optout=None, **kw):
    e = {"id": id, "name": name, "kind": kind, "url": url, "steps": list(steps), "needs": list(needs), "automated": False,
         "source": (f"{GUIDE}; {source or url}" if guide else (source or url))}
    if template:
        e["search_url_template"] = template
    if optout:
        e["optout_url"] = optout
    if links:
        e["links"] = [{"label": l, "url": u} for l, u in links]
    e.update(kw)
    return e


CANDIDATES = [
    # ---------------- automated (run by the server, own identifiers only) ----------------
    {"id": "hibp_breaches", "name": "Have I Been Pwned — data breaches", "kind": "breach", "url": "https://haveibeenpwned.com/",
     "steps": ["Change the password for that site.", "Turn on 2-step sign-in for that site.",
               "If you used the same password anywhere else, change it there too."],
     "needs": ["email"], "automated": True,
     "api": {"endpoint": "https://haveibeenpwned.com/api/v3/breachedaccount/{email}", "key_env": "HIBP_API_KEY", "client": "breach.py"},
     "source": "https://haveibeenpwned.com/API/v3"},
    {"id": "hibp_pastes", "name": "Have I Been Pwned — pastes", "kind": "paste", "url": "https://haveibeenpwned.com/Pastes",
     "steps": ["Change your email password now, then the passwords of any account that used the same one.",
               "Turn on 2-step sign-in for your email.", "Watch for emails pretending to be a company you use."],
     "needs": ["email"], "automated": True,
     "api": {"endpoint": "https://haveibeenpwned.com/api/v3/pasteaccount/{email}", "key_env": "HIBP_API_KEY", "client": "breach.py"},
     "source": "https://haveibeenpwned.com/API/v3"},
    {"id": "gravatar", "name": "Gravatar public profile", "kind": "profile", "url": "https://gravatar.com/",
     "optout_url": "https://gravatar.com/profile",
     "steps": ["Sign in to Gravatar with that email.", "Remove anything you do not want public (name, location, links), "
               "or hide the profile.", "If you do not use it, close the account."],
     "needs": ["email"], "automated": True,
     "api": {"endpoint": "https://gravatar.com/{sha256}.json", "hash": "sha256 of the trimmed, lower-case email"},
     "source": "https://docs.gravatar.com/"},
    {"id": "whatsmyname", "name": "WhatsMyName username check", "kind": "profile",
     "url": "https://github.com/WebBreacher/WhatsMyName",
     "steps": ["Look at each account found with your username.", "If it is yours and you no longer use it, delete it.",
               "If it is not yours, nothing to do — someone else uses the same name."],
     "needs": ["username"], "automated": True,
     "api": {"dataset": "wmn-data.json", "license": "CC BY-SA 4.0", "rules": "e_code/e_string/m_code/m_string"},
     "source": f"{GUIDE}; https://github.com/WebBreacher/WhatsMyName"},

    # ---------------- people-search sites: the guide's checklist order first ----------------
    broker("whitepages", "Whitepages", "https://www.whitepages.com/", "https://www.whitepages.com/suppression-requests",
           "https://www.whitepages.com/name/{first_dash}-{last_dash}/{city_dash}-{state}", guide=True,
           extra="Whitepages checks by phone: it calls the number you give with a code."),
    broker("spokeo", "Spokeo", "https://www.spokeo.com/", "https://www.spokeo.com/optout",
           "https://www.spokeo.com/{first_dash}-{last_dash}/{state_name_dash}/{city_dash}", guide=True),
    broker("beenverified", "BeenVerified", "https://www.beenverified.com/", "https://www.beenverified.com/app/optout/search",
           "https://www.beenverified.com/people/{first_dash}-{last_dash}/", guide=True),
    broker("intelius", "Intelius", "https://www.intelius.com/", "https://www.intelius.com/opt-out",
           "https://www.intelius.com/people-search/{first_dash}-{last_dash}/", guide=True,
           alt=["https://suppression.peopleconnect.us/login"]),
    broker("radaris", "Radaris", "https://radaris.com/", "https://radaris.com/control/privacy",
           "https://radaris.com/p/{first}/{last}/", guide=True),
    broker("mylife", "MyLife", "https://www.mylife.com/", "https://www.mylife.com/ccpa/index.pubview", None, guide=True,
           extra="MyLife removals go through its support / privacy request page: ask them to remove your listing and keep the reply.",
           alt=["https://www.mylife.com/privacy-policy"]),
    broker("truepeoplesearch", "TruePeopleSearch", "https://www.truepeoplesearch.com/", "https://www.truepeoplesearch.com/removal",
           "https://www.truepeoplesearch.com/results?name={first}%20{last}&citystatezip={city}%2C%20{state}", guide=True),
    broker("fastpeoplesearch", "FastPeopleSearch", "https://www.fastpeoplesearch.com/", "https://www.fastpeoplesearch.com/removal",
           "https://www.fastpeoplesearch.com/name/{first_dash}-{last_dash}_{city_dash}-{state}", guide=True),
    broker("thatsthem", "ThatsThem", "https://thatsthem.com/", "https://thatsthem.com/optout",
           "https://thatsthem.com/name/{first_dash}-{last_dash}/{city_dash}-{state}", guide=True),
    broker("peoplefinders", "PeopleFinders", "https://www.peoplefinders.com/", "https://www.peoplefinders.com/opt-out",
           "https://www.peoplefinders.com/name/{first_dash}-{last_dash}", guide=True),
    # ---------------- the rest of the contract's list ----------------
    broker("peopleconnect", "PeopleConnect (TruthFinder, Instant Checkmate, US Search, Intelius)", "https://www.peopleconnect.us/",
           "https://suppression.peopleconnect.us/login", None, needs=("email",),
           extra="One PeopleConnect request covers TruthFinder, Instant Checkmate, US Search and Intelius."),
    broker("usphonebook", "USPhoneBook", "https://www.usphonebook.com/", "https://www.usphonebook.com/opt-out",
           "https://www.usphonebook.com/{phone_dashed}", needs=("phone",)),
    broker("nuwber", "Nuwber", "https://nuwber.com/", "https://nuwber.com/removal/link",
           "https://nuwber.com/search?name={first}%20{last}&city={city}&state={state}"),
    broker("clustrmaps", "ClustrMaps", "https://clustrmaps.com/", "https://clustrmaps.com/bl/opt-out",
           "https://clustrmaps.com/persons/{first_dash}-{last_dash}", needs=("name",)),
    broker("cyberbackgroundchecks", "CyberBackgroundChecks", "https://www.cyberbackgroundchecks.com/",
           "https://www.cyberbackgroundchecks.com/removal",
           "https://www.cyberbackgroundchecks.com/people/{first_dash}-{last_dash}/{state}/{city_dash}"),
    broker("familytreenow", "FamilyTreeNow", "https://www.familytreenow.com/", "https://www.familytreenow.com/optout",
           "https://www.familytreenow.com/search/genealogy/results?first={first}&last={last}&citystatezip={city}%2C%20{state}"),
    broker("peekyou", "PeekYou", "https://www.peekyou.com/", "https://www.peekyou.com/about/contact/optout/",
           "https://www.peekyou.com/{first}_{last}", needs=("name",)),
    broker("addresses", "Addresses.com", "https://www.addresses.com/", "https://www.addresses.com/optout.php",
           "https://www.addresses.com/people/{first}+{last}/{city}+{state}"),
    broker("smartbackgroundchecks", "SmartBackgroundChecks", "https://www.smartbackgroundchecks.com/",
           "https://www.smartbackgroundchecks.com/optout",
           "https://www.smartbackgroundchecks.com/people/{first_dash}-{last_dash}/{city_dash}/{state}"),
    broker("zabasearch", "Zabasearch", "https://www.zabasearch.com/", "https://www.zabasearch.com/block_records/",
           "https://www.zabasearch.com/people/{first}+{last}/{state}/", needs=("name", "state"),
           alt=["https://suppression.peopleconnect.us/login"]),
    broker("anywho", "AnyWho", "https://www.anywho.com/", "https://www.anywho.com/optout",
           "https://www.anywho.com/people/{first}+{last}/{state_name}/{city}",
           alt=["https://www.intelius.com/opt-out", "https://suppression.peopleconnect.us/login"]),
    broker("infotracer", "InfoTracer", "https://infotracer.com/", "https://infotracer.com/optout/", None),

    # ---------------- optional paid removal services (listed, not endorsed) ----------------
    page("incogni", "Incogni (paid removal service)", "service", "https://incogni.com/",
         ["An optional paid service that sends removal requests to many people-search sites for you.",
          "Guardian does not endorse it. Doing the opt-outs yourself (the list above) is free."], guide=True, paid=True),
    page("optery", "Optery (removal service, free tier)", "service", "https://www.optery.com/",
         ["An optional removal service. Its free tier shows which people-search sites list you; removal is paid.",
          "Guardian does not endorse it. Doing the opt-outs yourself (the list above) is free."], guide=True, paid=True),

    # ---------------- search engines ----------------
    page("google_results_about_you", "Google — Results about you", "search", "https://myactivity.google.com/results-about-you",
         ["Sign in to your Google account.", "Add your name, phone, email and home address so Google can watch for them.",
          "When Google shows a result with your contact details, ask for it to be removed from Google Search.",
          "This removes it from Google, not from the website itself — use the people-search opt-outs too."],
         needs=("name",), source="https://support.google.com/websearch/answer/12719076", guide=True,
         links=[("How it works", "https://support.google.com/websearch/answer/12719076")]),
    page("google_removal_request", "Google — remove personal information from Search", "search",
         "https://support.google.com/websearch/troubleshooter/9685456",
         ["Answer the questions about what you want removed (contact details, ID numbers, images).",
          "Paste the web address of the page and of the Google search that shows it.", "Keep the confirmation email."]),
    page("bing_removal", "Bing — content removal", "search", "https://www.bing.com/webmaster/tools/contentremoval",
         ["Use this when a page has already been removed or changed but Bing still shows the old version.",
          "Paste the page's web address and send the request."],
         links=[("Report a concern to Bing", "https://www.microsoft.com/en-us/concern/bing")]),
    page("search_name_city", "Google search: \"your name\" + your town", "search", "https://www.google.com/",
         ["Open the search and look through the first two pages.", "Note any page that shows your address, phone or family.",
          "Ask each site to remove it, and use Google's 'Results about you' for what Google shows."],
         needs=("name", "city"), template="https://www.google.com/search?q=%22{full}%22+%22{city}%22", guide=True),
    page("search_name_phone", "Google search: \"your name\" + your phone", "search", "https://www.google.com/",
         ["Open the search and look for pages that pair your name with your number.",
          "Ask each site to remove it."], needs=("name", "phone"),
         template="https://www.google.com/search?q=%22{full}%22+%22{phone_dashed}%22", guide=True),
    page("search_email", "Google search: \"your email\"", "search", "https://www.google.com/",
         ["Open the search and look for pages that show your email address.",
          "If it is on a forum or an old profile you own, edit or delete it."], needs=("email",),
         template="https://www.google.com/search?q=%22{email}%22", guide=True),
    page("reverse_image", "Reverse image search (your own photo)", "search", "https://images.google.com/",
         ["Open Google Images or Google Lens and tap the camera icon.", "Upload a photo of yourself that you use online.",
          "Look for copies of your photo on accounts that are not yours — that can be a fake profile. Report it to that site."],
         guide=True, links=[("Google Lens", "https://lens.google.com/")]),

    # ---------------- credit & government ----------------
    page("equifax_freeze", "Equifax credit freeze", "credit", "https://www.equifax.com/personal/credit-report-services/credit-freeze/",
         ["Freezing your credit is free and does not hurt your score.", "Create or sign in to a myEquifax account and place the freeze.",
          "Keep the PIN or account details safe — you need them to lift the freeze when you apply for credit."]),
    page("experian_freeze", "Experian credit freeze", "credit", "https://www.experian.com/freeze/center.html",
         ["Freezing your credit is free.", "Place the freeze online, or call 888-397-3742.", "Keep the PIN safe."]),
    page("transunion_freeze", "TransUnion credit freeze", "credit", "https://www.transunion.com/credit-freeze",
         ["Freezing your credit is free.", "Create a TransUnion account and place the freeze.", "Keep your sign-in safe."],
         alt=["https://service.transunion.com/dss/freeze.page"]),
    page("innovis_freeze", "Innovis security freeze", "credit", "https://www.innovis.com/personal/securityFreeze",
         ["Innovis is a smaller credit bureau; a free freeze there closes one more door."]),
    page("nctue_freeze", "NCTUE (utility and phone accounts) freeze", "credit", "https://www.nctue.com/consumers",
         ["NCTUE holds records used when someone opens phone, TV or utility accounts.", "Place a free security freeze."]),
    page("chexsystems_freeze", "ChexSystems security freeze", "credit", "https://www.chexsystems.com/security-freeze/place-freeze",
         ["ChexSystems is used when someone opens a bank account in your name.", "Place a free security freeze."]),
    page("optoutprescreen", "Stop pre-approved credit offers (OptOutPrescreen)", "credit", "https://www.optoutprescreen.com/",
         ["This is the official site run by the credit bureaus.", "Opt out for 5 years online, or permanently by mail.",
          "Fewer offers in the mailbox means fewer to steal."]),
    page("identitytheft_gov", "IdentityTheft.gov (FTC)", "gov", "https://www.identitytheft.gov/",
         ["If someone used your information, report it here.", "You get a personal recovery plan and letters to send."]),
    page("irs_ip_pin", "IRS Identity Protection PIN", "gov", "https://www.irs.gov/identity-theft-fraud-scams/get-an-identity-protection-pin",
         ["An IP PIN stops anyone else filing a tax return with your Social Security number.", "Get one online; it changes each year."]),
    page("ssa_my_account", "Social Security — my Social Security", "gov", "https://www.ssa.gov/myaccount/",
         ["Create your own account before someone else does it in your name.", "Check your earnings record once a year."]),
    page("usps_informed_delivery", "USPS Informed Delivery", "gov", "https://informeddelivery.usps.com/",
         ["Sign up so you see your mail before it arrives, and so nobody else can sign up for your address."]),
    page("dmachoice", "DMAchoice (junk mail opt-out)", "gov", "https://www.dmachoice.org/",
         ["Register to get less marketing mail. It costs a small fee and lasts 10 years."]),

    # ---------------- Google: what Google knows (the guide's review) ----------------
    page("google_my_activity", "Google — My Activity", "google", "https://myactivity.google.com/",
         ["Look through what Google saved (searches, YouTube, places).", "Delete what you do not want kept."], guide=True),
    page("google_ad_center", "Google — My Ad Center", "google", "https://myadcenter.google.com/",
         ["Turn off personalised ads, or remove the topics you do not want used."], guide=True,
         alt=["https://adssettings.google.com/", "https://support.google.com/My-Ad-Center-Help/answer/12155656"]),
    page("google_assistant_activity", "Google — Assistant activity", "google", "https://myactivity.google.com/product/assistant",
         ["Review and delete voice recordings and Assistant history."], guide=True),
    page("google_takeout", "Google Takeout (download your data)", "google", "https://takeout.google.com/",
         ["Download a copy of your data before you delete anything you may want later."], guide=True),
    page("google_dashboard", "Google — account dashboard", "google", "https://myaccount.google.com/dashboard",
         ["See every Google service that holds your data and how much."], guide=True),
    page("google_auto_delete", "Google — auto-delete after 3 months", "google", "https://myactivity.google.com/activitycontrols",
         ["Open Web & App Activity, then Auto-delete, and choose 'older than 3 months'.",
          "Do the same for YouTube history and Location history / Timeline."], guide=True),
    page("google_purchases", "Google — purchases Google found in your email", "google", "https://myaccount.google.com/purchases",
         ["Review the purchases and reservations Google collected from Gmail receipts; delete what you do not want kept."], guide=True,
         alt=["https://myactivity.google.com/purchases"]),
    page("google_results_about_you_review", "Google — Results about you (review)", "google", "https://myactivity.google.com/results-about-you",
         ["Check this every few months: it lists search results that show your contact details."], guide=True),
    page("google_maps_timeline", "Google Maps Timeline", "google", "https://support.google.com/maps/answer/6258979",
         ["Timeline now lives on your phone: open Google Maps, tap your picture, then 'Your Timeline'.",
          "Delete the history you do not want, or turn Timeline off."], guide=True),
    page("google_connections", "Google — third-party connections", "google", "https://myaccount.google.com/connections",
         ["Remove apps and sites you no longer use that can sign in with Google or see your data."], guide=True),
    page("google_device_activity", "Google — devices signed in", "google", "https://myaccount.google.com/device-activity",
         ["Sign out any phone or computer you do not recognise, then change your Google password."], guide=True),

    # ---------------- accounts: Apple, iPhone access, password lockdown ----------------
    page("apple_sign_in_review", "Sign in with Apple / Apple Account review", "account", "https://support.apple.com/en-us/102571",
         ["On iPhone: Settings → your name → Sign-In & Security → Sign in with Apple.",
          "Stop using Apple sign-in for apps you no longer use.",
          "Settings → your name → check the devices list at the bottom; remove any you do not own."], guide=True),
    page("iphone_access_check", "Is someone else in your iPhone? (six checks)", "account",
         "https://support.apple.com/guide/personal-safety/welcome/web",
         ["Settings → Messages → Send & Receive, and Settings → FaceTime: only your own numbers and emails should be listed.",
          "Find My → People: stop sharing your location with anyone you did not choose.",
          "Settings → your name: scroll to the devices on your Apple Account and remove any you do not own.",
          "Open the Phone app and dial *#21# to see if your calls are being forwarded; dial ##002# to cancel all forwarding.",
          "Settings → Face ID & Passcode: if 'Set Up an Alternate Appearance' is already used and it is not you, reset Face ID.",
          "Settings → General → VPN & Device Management: remove any profile you did not install (a work or school phone may have one)."],
         guide=True, links=[("Apple Safety Check", "https://support.apple.com/guide/personal-safety/use-safety-check-ips2aad835e1/web")]),
    page("password_lockdown", "Password lockdown, in the right order", "account", "https://haveibeenpwned.com/Passwords",
         ["First change any leaked password you still use.",
          "Change your email password next — whoever has your email can reset everything else.",
          "In your email settings, check forwarding rules and recent sign-in activity; remove anything you did not set up.",
          "Start using a password manager so every site gets its own password.",
          "Turn on 2-step sign-in with an authenticator app rather than text-message codes.",
          "Where a site offers passkeys, switch to them."], guide=True,
         links=[("Check a password safely (Pwned Passwords)", "https://haveibeenpwned.com/Passwords")]),

    # ---------------- phone: hijack / forwarding codes (read-only checks, plus the cancel codes) ----------------
    page("phone_hijack_codes", "Is your phone being forwarded? (check codes)", "phone",
         "https://www.fcc.gov/consumers/guides/cell-phone-fraud",
         ["Dial these in the Phone app and press call. Each one only shows a status, except the cancel codes.",
          "*#21# — shows whether all your calls are being forwarded somewhere.",
          "*#61# — shows where unanswered calls go.",
          "*#62# — shows where calls go when your phone is off or out of signal.",
          "*#67# — shows where calls go when you are busy.",
          "*#33# — shows whether call barring is on.",
          "*#06# — shows your phone's IMEI number (write it down in case the phone is stolen).",
          "##002# — cancels all call forwarding (GSM carriers such as AT&T and T-Mobile).",
          "On Verizon, dial *73 to cancel forwarding that was set with *72.",
          "If forwarding was on and you did not set it, call your carrier from another phone and ask for a port-out / SIM PIN."],
         guide=True, links=[("Verizon call forwarding help", "https://www.verizon.com/support/call-forwarding-faqs/")],
         alt=["https://www.fcc.gov/consumers/guides/protect-yourself-sim-swapping-schemes-and-port-out-fraud",
              "https://www.verizon.com/support/call-forwarding-faqs/"]),
]

PROFILE_DELETE = [  # profile kind: where to delete an account found by the username check (matched by WhatsMyName name)
    ("facebook", "Facebook", "https://www.facebook.com/help/224562897555674", ["Facebook"]),
    ("instagram", "Instagram", "https://help.instagram.com/139886812848894", ["Instagram"]),
    ("reddit", "Reddit", "https://support.reddithelp.com/hc/en-us/articles/115015694572", ["Reddit"]),
    ("github", "GitHub", "https://docs.github.com/en/account-and-profile/setting-up-and-managing-your-personal-account-on-github/managing-your-personal-account/deleting-your-personal-account", ["GitHub (User)", "GitHub (Gists)"]),
    ("pinterest", "Pinterest", "https://help.pinterest.com/en/article/deactivate-or-close-your-account", ["Pinterest"]),
    ("tiktok", "TikTok", "https://support.tiktok.com/en/account-and-privacy/deleting-an-account/deleting-an-account", ["TikTok"]),
    ("youtube", "YouTube", "https://support.google.com/youtube/answer/55759", ["YouTube Channel", "YouTube User", "YouTube User2"]),
    ("tumblr", "Tumblr", "https://help.tumblr.com/hc/en-us/articles/226270148-Deleting-your-account", ["tumblr"]),
    ("twitch", "Twitch", "https://help.twitch.tv/s/article/how-to-delete-your-account", ["Twitch"]),
    ("snapchat", "Snapchat", "https://help.snapchat.com/hc/en-us/articles/7012304746644", ["Snapchat"]),
    ("spotify", "Spotify", "https://support.spotify.com/us/article/close-account/", ["Spotify"]),
    ("soundcloud", "SoundCloud", "https://help.soundcloud.com/hc/en-us/articles/115003449627", ["SoundCloud"]),
    ("flickr", "Flickr", "https://help.flickr.com/delete-your-flickr-account-SkGWS5KL", ["Flickr"]),
    ("vimeo", "Vimeo", "https://help.vimeo.com/hc/en-us/articles/12426079530769", ["Vimeo"]),
    ("medium", "Medium", "https://help.medium.com/hc/en-us/articles/214895807", ["Medium"]),
    ("quora", "Quora", "https://help.quora.com/hc/en-us/articles/360000703786", ["Quora"]),
    ("etsy", "Etsy", "https://help.etsy.com/hc/en-us/articles/115015601587", ["Etsy"]),
    ("ebay", "eBay", "https://www.ebay.com/help/account/changing-account-settings/closing-account?id=4213", ["eBay"]),
    ("steam", "Steam", "https://help.steampowered.com/en/faqs/view/71AB-D31D-1D0B-E4E9", ["Steam"]),
    ("roblox", "Roblox", "https://en.help.roblox.com/hc/en-us/articles/203314310", ["Roblox"]),
    ("patreon", "Patreon", "https://support.patreon.com/hc/en-us/articles/203912739", ["Patreon"]),
    ("duolingo", "Duolingo", "https://support.duolingo.com/hc/en-us/articles/204070970", ["Duolingo"]),
    ("venmo", "Venmo", "https://help.venmo.com/hc/en-us/articles/210413717", ["Venmo"]),
    ("strava", "Strava", "https://support.strava.com/hc/en-us/articles/216919047", ["Strava"]),
    ("imgur", "Imgur", "https://help.imgur.com/hc/en-us/articles/210076633", ["Imgur"]),
    ("deviantart", "DeviantArt", "https://www.deviantartsupport.com/en/article/how-do-i-deactivate-my-account", ["DeviantArt"]),
    ("letterboxd", "Letterboxd", "https://letterboxd.com/settings/", ["Letterboxd"]),
    ("telegram", "Telegram", "https://my.telegram.org/auth?to=delete", ["Telegram"]),
    ("vk", "VK", "https://vk.com/faq18072", ["VK"]),
    ("threads", "Threads", "https://help.instagram.com/1150427962437064", ["Threads"]),
]
for pid, name, url, aliases in PROFILE_DELETE:
    CANDIDATES.append(page(f"delete_{pid}", f"{name} — delete your account", "profile", url,
                           [f"If this {name} account is yours and you no longer use it, delete it.",
                            "Download anything you want to keep first.",
                            "If it is not yours, nothing to do — someone else uses the same name."],
                           needs=("username",), aliases=aliases))


PLACEHOLDER_NEEDS = {"first": "name", "last": "name", "full": "name", "city": "city", "state": "state", "state_name": "state",
                     "phone": "phone", "phone_dashed": "phone", "email": "email", "username": "username"}


def needs_of(template: str) -> list[str]:
    out = []
    for ph in re.findall(r"\{([a-z_]+)\}", template):
        n = PLACEHOLDER_NEEDS.get(ph.removesuffix("_dash"))
        if n and n not in out:
            out.append(n)
    return out


def _same_page(a: str, b: str) -> bool:
    ua, ub = httpx.URL(a), httpx.URL(b)
    return ua.host.removeprefix("www.") == ub.host.removeprefix("www.") and ua.path.rstrip("/") == ub.path.rstrip("/")


# Opt-out pages that block scripts but open for a person; re-checked by hand in a real browser.
BROWSER_VERIFIED = {
    "whitepages": {"url": "https://www.whitepages.com/suppression-requests", "date": "2026-10-21"},
    "beenverified": {"url": "https://www.beenverified.com/app/optout/search", "date": "2026-10-21"},
    "truepeoplesearch": {"url": "https://www.truepeoplesearch.com/removal", "date": "2026-10-21"},
    "fastpeoplesearch": {"url": "https://www.fastpeoplesearch.com/optout", "date": "2026-10-21"},
    "peoplefinders": {"url": "https://www.peoplefinders.com/opt-out", "date": "2026-10-21"},
    "transunion_freeze": {"url": "https://www.transunion.com/credit-freeze", "date": "2026-10-21"},
    "mylife": {"url": "https://www.mylife.com/privacyrequest", "date": "2026-10-21"},
}

# ====================================================================== Part 7B: removal requests ("Opt me out")
# For each people-search site: its own privacy-policy page(s), read here, and the email domains that count as its own.
# Only an address actually printed on that page (in the page text, or in Cloudflare's standard email-protection
# encoding of it) is used, and only when it is printed next to words about requests / deletion / opting out. The page
# URL it was read from is recorded as privacy_email_source. A page behind a bot wall leaves privacy_email empty unless
# it is in PRIVACY_BROWSER_VERIFIED (read by hand in a real browser on that date).
PRIVACY_PAGES = {
    "whitepages": (["https://www.whitepages.com/privacy"], ["whitepages.com"]),
    "spokeo": (["https://www.spokeo.com/privacy-policy"], ["spokeo.com"]),
    "beenverified": (["https://www.beenverified.com/faq/privacy/"], ["beenverified.com"]),
    # Intelius is a PeopleConnect brand; PeopleConnect's own privacy policy lists each brand's privacy address
    "intelius": (["https://www.intelius.com/privacy-policy/", "https://peopleconnect.us/privacy-policy/"], ["intelius.com"]),
    "mylife": (["https://www.mylife.com/privacy-policy"], ["mylife.com"]),
    "truepeoplesearch": (["https://www.truepeoplesearch.com/privacy"], ["truepeoplesearch.com"]),
    "fastpeoplesearch": (["https://www.fastpeoplesearch.com/privacy"], ["fastpeoplesearch.com"]),
    "thatsthem": ([], ["thatsthem.com"]),                     # the site links no privacy policy (only its opt-out page)
    "peoplefinders": (["https://www.peoplefinders.com/about/privacy"], ["peoplefinders.com"]),
    "peopleconnect": (["https://peopleconnect.us/privacy-policy/"], ["peopleconnect.us"]),
    "usphonebook": (["https://www.usphonebook.com/privacy"], ["usphonebook.com"]),
    "smartbackgroundchecks": (["https://www.smartbackgroundchecks.com/privacy"], ["smartbackgroundchecks.com"]),
    "zabasearch": (["https://www.intelius.com/privacy-policy/"], ["intelius.com"]),   # its own Privacy link opens this page
    "anywho": (["https://www.anywho.com/privacy"], ["anywho.com"]),
    "infotracer": (["https://infotracer.com/privacy/"], ["infotracer.com"]),
    "radaris": (["https://radaris.com/page/privacy"], ["radaris.com"]),
    "peekyou": (["https://www.peekyou.com/about/privacy/"], ["peekyou.com"]),
}
# Privacy pages that block scripts, read by hand in a real browser. Only addresses seen on the broker's own page.
PRIVACY_BROWSER_VERIFIED: dict[str, dict] = {
    # "You may also opt-out by emailing support@whitepages.com" (State-specific rights section)
    "whitepages": {"email": "support@whitepages.com", "page": "https://www.whitepages.com/privacy", "date": "2026-10-21"},
    # "To exercise your rights, you may contact us by email at membersupport@mylife.com"
    "mylife": {"email": "membersupport@mylife.com", "page": "https://www.mylife.com/privacy-policy", "date": "2026-10-22"},
    # "would like to exercise available rights, you can visit our Privacy Center here or email us at privacy@intelius.com"
    "intelius": {"email": "privacy@intelius.com", "page": "https://www.intelius.com/privacy-policy/", "date": "2026-10-22"},
    # ZabaSearch's own "Privacy" link opens the Intelius privacy policy above (same operator), which prints this address
    "zabasearch": {"email": "privacy@intelius.com", "page": "https://www.intelius.com/privacy-policy/", "date": "2026-10-22",
                   "domains": ["intelius.com"]},
    # "Request to Correct ... emailing us at customercare@peoplefinders.com" (its privacy notice moved to /about/privacy)
    "peoplefinders": {"email": "customercare@peoplefinders.com", "page": "https://www.peoplefinders.com/about/privacy", "date": "2026-10-22"},
}
# Read by hand and left WITHOUT an address (2026-10-22): truepeoplesearch.com/privacy prints support@ only as an
# accessibility contact (same wording as FastPeopleSearch / SmartBackgroundChecks, which scripts can read); thatsthem.com
# links no privacy policy at all (only its opt-out page).

# What each opt-out form asks for and what the site makes a person do. Read from the opt-out page where scripts can
# read it (input fields, CAPTCHA widgets); otherwise from the site's own published opt-out steps. typical_days is how
# long the site says (or usually takes) to remove a listing after the request is confirmed.
FORM_FIELDS = ("listing_url", "name", "city", "state", "email", "phone", "address", "zip", "age")
REQUIRES = ("captcha", "email_confirm", "id_upload", "phone_confirm")
FORM_INFO = {
    "whitepages": {"form_fields": ["listing_url", "phone"], "requires": ["captcha", "phone_confirm"], "typical_days": 1},
    "spokeo": {"form_fields": ["listing_url", "email"], "requires": ["captcha", "email_confirm"], "typical_days": 3},
    "beenverified": {"form_fields": ["name", "state", "email"], "requires": ["email_confirm"], "typical_days": 2},
    "intelius": {"form_fields": ["email", "name", "state"], "requires": ["email_confirm"], "typical_days": 7},
    "mylife": {"form_fields": ["name", "email", "address", "city", "state", "zip"], "requires": ["email_confirm"], "typical_days": 10},
    "truepeoplesearch": {"form_fields": ["name", "city", "state", "email"], "requires": ["captcha", "email_confirm"], "typical_days": 3},
    "fastpeoplesearch": {"form_fields": ["email", "name", "city", "state"], "requires": ["captcha", "email_confirm"], "typical_days": 3},
    "thatsthem": {"form_fields": ["name", "address", "city", "state", "zip", "phone", "email"], "requires": ["captcha"], "typical_days": 7},
    "peoplefinders": {"form_fields": ["name", "state", "email"], "requires": ["email_confirm"], "typical_days": 3},
    "peopleconnect": {"form_fields": ["email", "name", "state"], "requires": ["email_confirm"], "typical_days": 7},
    "usphonebook": {"form_fields": ["name", "city", "state", "email"], "requires": ["captcha", "email_confirm"], "typical_days": 2},
    "smartbackgroundchecks": {"form_fields": ["email", "name", "city", "state"], "requires": ["captcha", "email_confirm"], "typical_days": 3},
    "zabasearch": {"form_fields": ["email", "name", "state"], "requires": ["email_confirm"], "typical_days": 7},
    "anywho": {"form_fields": ["listing_url", "email"], "requires": ["captcha", "email_confirm"], "typical_days": 3},
    "infotracer": {"form_fields": ["name", "address", "city", "state", "zip", "email"], "requires": ["captcha"], "typical_days": 7},
}
CAPTCHA_RX = re.compile(r"g-recaptcha|recaptcha/api|hcaptcha|challenges\.cloudflare\.com/turnstile|cf-turnstile", re.I)
EMAIL_TEXT_RX = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
RIGHTS_RX = re.compile(r"delet|opt[- ]?out|do not sell|sell or share|right to|your rights|privacy request|request|erasure|exercise|"
                       r"remov|information practices|privacy practices", re.I)
WALL_RX = re.compile(r"just a moment|attention required|security challenge|checking your browser|captcha challenge|access denied", re.I)
GONE_RX = re.compile(r"domain (name )?has been transferred|domain name [\w.-]+ is now controlled by|this domain (is|has been) (seized|for sale)", re.I)

# Statewide and national opt-outs (catalog kind "optout"): a link and the steps; nothing is filled in by Guardian.
# California DROP (Delete Act, SB 362) is run by the California Privacy Protection Agency; its address is checked
# on cppa.ca.gov at build time: the agency's data broker registry page must link its consumer site privacy.ca.gov/drop/,
# and that page must link the platform itself (verify_drop).
CA_DROP_REGISTRY = "https://cppa.ca.gov/data_broker_registry/"
CA_DROP_INFO = "https://privacy.ca.gov/drop/"
OPTOUTS = [
    page("optout_ca_drop", "California: Delete Request and Opt-out Platform (DROP)", "optout", "https://consumer.drop.privacy.ca.gov/",
         ["For California residents only. It is free: one request goes to every data broker registered with the state.",
          "Open the DROP site and confirm that you live in California (it uses the state's California Identity Gateway; "
          "you can type your details or use an existing Login.gov account).",
          "Add the basic details brokers need to find you — you choose how much — and submit once.",
          "Brokers must check DROP at least every 45 days. It can take up to 90 days before the status shows on the DROP site."],
         source=CA_DROP_REGISTRY, only_state="CA", requires=[], links=[("How DROP works", CA_DROP_INFO)]),
    page("optout_prescreen", "Stop pre-approved credit and insurance offers", "optout", "https://www.optoutprescreen.com/",
         ["This is the official site run by the credit bureaus.", "Choose 'Opt out for 5 years' online, or print the form to opt out for good.",
          "It may ask for your Social Security number and date of birth: type those yourself on that site only."], requires=[]),
    page("optout_dmachoice", "DMAchoice: less marketing mail", "optout", "https://www.dmachoice.org/",
         ["Register (a small fee, valid for 10 years) and choose which kinds of marketing mail to stop."], requires=["email_confirm"]),
    page("optout_nai", "NAI: limit ad tracking", "optout", "https://thenai.org/how-to-opt-out/",
         ["Add the NAI's Global Privacy Control extension to Chrome, or turn on Global Privacy Control in your browser: "
          "it asks every site you visit not to sell or share your information.",
          "Follow the NAI's guides for the ad settings on your phone and your TV."],
         alt=["https://optout.networkadvertising.org/"], requires=[]),
    page("optout_daa", "DAA WebChoices: opt out of interest-based ads", "optout", "https://optout.aboutads.info/",
         ["Open the page on each browser you use, tick the companies (or all of them) and tap 'Submit your choices'.",
          "Clearing cookies undoes it; the page offers a 'Protect My Choices' extension that keeps it.",
          "On a phone, use the AppChoices app from the same group."],
         links=[("AppChoices for phones", "https://youradchoices.com/appchoices")], requires=[]),
    page("optout_google_ads", "Google: turn off personalised ads", "optout", "https://myadcenter.google.com/",
         ["Sign in to Google and open My Ad Center (if the link opens Google's help page, tap its link to My Ad Center).",
          "Switch 'Personalised ads' off."],
         alt=["https://adssettings.google.com/"], requires=[]),
]
# Opt-out pages that block scripts but open for a person (checked by hand in a real browser).
OPTOUT_BROWSER_VERIFIED = {
    "optout_daa": {"url": "https://optout.aboutads.info/", "date": "2026-10-22"},     # answers scripts with 429; the WebChoices tool loads
    "optout_nai": {"url": "https://thenai.org/how-to-opt-out/", "date": "2026-10-22"},  # optout.networkadvertising.org now lands here
}


def cf_decode(hexstr: str) -> str:
    """Cloudflare's standard email-protection encoding: the first byte is the key, every later byte XOR key."""
    try:
        key = int(hexstr[:2], 16)
        return "".join(chr(int(hexstr[i:i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))
    except ValueError:
        return ""


def page_text(html_src: str) -> str:
    """Visible text with Cloudflare-protected addresses put back; scripts and styles (incl. JSON-LD) left out."""
    s = re.sub(r'<a[^>]*href="/cdn-cgi/l/email-protection#([0-9a-fA-F]+)"[^>]*>.*?</a>', lambda m: " " + cf_decode(m.group(1)) + " ",
               html_src, flags=re.S | re.I)
    s = re.sub(r'<[^>]*data-cfemail="([0-9a-fA-F]+)"[^>]*>.*?</[^>]+>', lambda m: " " + cf_decode(m.group(1)) + " ", s, flags=re.S | re.I)
    s = re.sub(r"<script.*?</script>|<style.*?</style>|<noscript.*?</noscript>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    import html as _html
    return re.sub(r"\s+", " ", _html.unescape(s))


def pick_privacy_email(text: str, domains: list[str]) -> tuple[str | None, str]:
    """(address, why). Only the broker's own domains; only addresses printed next to words about requests, deletion
    or opting out; the address mentioned most in that context wins, a privacy@ style address breaks a tie."""
    scores: dict[str, int] = {}
    for m in EMAIL_TEXT_RX.finditer(text):
        addr = m.group(0).strip(".").lower()
        dom = addr.rsplit("@", 1)[1]
        if not any(dom == d or dom.endswith("." + d) for d in domains):
            continue
        window = text[max(0, m.start() - 250):m.end() + 120]
        scores.setdefault(addr, 0)
        if RIGHTS_RX.search(window):
            scores[addr] += 1
    best = sorted((a for a, n in scores.items() if n > 0), key=lambda a: (-scores[a], "privacy" not in a.split("@")[0], a))
    if not best:
        return None, ("no address of the site's own printed next to request / deletion words" if scores else
                      "no email address printed on the page")
    return best[0], f"printed {scores[best[0]]} time(s) next to request / deletion / opt-out words"


def privacy_pass(c: httpx.Client, entries: list[dict], dropped: list[dict], today: str) -> None:
    """Part 7B fields for every broker entry, read from the broker's own pages. Mutates entries / dropped."""
    for e in list(entries):
        if e["kind"] != "broker":
            continue
        pages, domains = PRIVACY_PAGES.get(e["id"], ([], []))
        info = FORM_INFO.get(e["id"], {})
        e["form_fields"] = list(info.get("form_fields", ["name", "city", "state", "email"]))
        e["requires"] = list(info.get("requires", []))
        e["typical_days"] = int(info.get("typical_days", 7))
        e["form_info_how"] = "the site's published opt-out steps"
        e["privacy_email"] = ""
        for k in ("privacy_email_source", "privacy_email_note", "privacy_email_checked", "privacy_email_how"):
            e.pop(k, None)
        gone = None
        # the opt-out page itself: still the site's page? which fields and CAPTCHA does a script see?
        for u in [e.get("optout_url")] + list(pages):
            if not u:
                continue
            try:
                r = c.get(u)
            except httpx.HTTPError as err:
                print(f"  priv {e['id']:24s} {u} -> {type(err).__name__}", flush=True)
                continue
            text = page_text(r.text)
            if GONE_RX.search(text[:3000]):
                gone = f"{httpx.URL(u).host} now shows a notice that the domain was transferred away from the site (checked {today})"
                break
            if u == e.get("optout_url") and r.status_code == 200 and not WALL_RX.search(text[:400]):
                if CAPTCHA_RX.search(r.text) and "captcha" not in e["requires"]:
                    e["requires"].append("captcha")
                if re.search(r"<(form|input)\b", r.text, re.I):
                    e["form_info_how"] = f"read from the opt-out page on {today}, plus the site's published steps"
        if gone:
            entries.remove(e)
            dropped.append({"id": e["id"], "name": e["name"], "kind": e["kind"], "tried": [e.get("optout_url")], "reason": gone,
                            "status": None, "checked": today, "entry": e})
            print(f"DROP {e['id']}: {gone}", flush=True)
            continue
        found_how = ""
        for u in pages:
            try:
                r = c.get(u)
            except httpx.HTTPError as err:
                found_how = f"{u}: {type(err).__name__}"
                continue
            text = page_text(r.text)
            if r.status_code >= 400 or WALL_RX.search(text[:400]):
                found_how = f"{u}: a bot wall answered (HTTP {r.status_code})"
                continue
            addr, why = pick_privacy_email(text, domains)
            print(f"  priv {e['id']:24s} {u} -> {r.status_code} {addr} ({why})", flush=True)
            if addr:
                e["privacy_email"], e["privacy_email_source"] = addr, str(r.url)
                e["privacy_email_checked"], e["privacy_email_how"] = today, f"read from the page by script: {why}"
                break
            found_how = f"{u}: {why}"
        if not e["privacy_email"] and PRIVACY_BROWSER_VERIFIED.get(e["id"]):
            v = PRIVACY_BROWSER_VERIFIED[e["id"]]
            e["privacy_email"], e["privacy_email_source"] = v["email"], v["page"]
            e["privacy_email_checked"], e["privacy_email_how"] = v["date"], f"read by hand in a browser on {v['date']} (bot wall for scripts)"
            domains = list(domains) + list(v.get("domains", []))
        if not e["privacy_email"]:
            e["privacy_email_note"] = found_how or "no privacy-policy page known"
        e["email_domains"] = sorted(set(domains) | {httpx.URL(u).host.removeprefix("www.") for u in (e.get("url"), e.get("optout_url")) if u})


def check(c: httpx.Client, url: str, relevant=None) -> tuple[bool, int | None, str, str]:
    """(ok, status, final_url, reason). HEAD first, then GET when HEAD is not 2xx/3xx; one retry on a network error.
    relevant=True: a redirect elsewhere must land on a page whose URL or title still says opt-out / delete."""
    last_status, final, reason = None, url, ""
    for method in ("HEAD", "GET", "GET"):
        try:
            r = c.request(method, url)
        except httpx.HTTPError as e:
            reason = type(e).__name__
            continue
        last_status, final = r.status_code, str(r.url)
        if 200 <= r.status_code < 400:
            if re.search(r"captcha|/challenge|cf_chl", final, re.I):     # a bot wall answered, not the page
                return False, r.status_code, final, "a bot check answered instead of the page"
            if relevant and not _same_page(url, final) and not relevant.search(final):
                body = r.text if method == "GET" else c.get(url).text
                m = re.search(r"<title[^>]*>(.*?)</title>", body or "", re.I | re.S)
                if not (m and relevant.search(m.group(1))):
                    return False, r.status_code, final, "redirected to an unrelated page"
            return True, r.status_code, final, ""
        reason = f"HTTP {r.status_code}"
        if method == "GET":
            break
    return False, last_status, final, reason or "no answer"


def verify_drop(c: httpx.Client, entry: dict, today: str) -> str | None:
    """The California DROP address must be the one the California Privacy Protection Agency links to from cppa.ca.gov.
    Returns a reason when it cannot be confirmed (the entry is then dropped)."""
    def links_of(url: str) -> tuple[int, str, set[str]]:
        r = c.get(url)
        return r.status_code, str(r.url), {str(r.url.join(h)) for h in re.findall(r'href=["\']([^"\']+)["\']', r.text)}
    try:
        st, final, reg = links_of(CA_DROP_REGISTRY)
        if st != 200 or httpx.URL(final).host.removeprefix("www.") != "cppa.ca.gov":
            return f"the cppa.ca.gov data broker registry page answered HTTP {st}"
        info_host, info_path = httpx.URL(CA_DROP_INFO).host, httpx.URL(CA_DROP_INFO).path.rstrip("/")
        if not any(httpx.URL(l).host == info_host and httpx.URL(l).path.rstrip("/").startswith(info_path) for l in reg):
            return f"cppa.ca.gov does not link to {CA_DROP_INFO}"
        want = httpx.URL(entry["url"]).host
        st, final2, info = links_of(CA_DROP_INFO)
        if st == 200 and any(httpx.URL(l).host == want for l in info):
            how = f"checked {today}"
        elif st in (403, 429) and DROP_BROWSER_VERIFIED.get("links") == entry["url"]:
            how = f"the second page blocks scripts; its 'Get started with DROP' link was read in a browser on {DROP_BROWSER_VERIFIED['date']}"
        else:
            return f"{CA_DROP_INFO} does not link to {want} (HTTP {st})"
    except httpx.HTTPError as err:
        return f"the DROP pages did not answer ({type(err).__name__})"
    entry["source"] = final
    entry["verified_on"] = f"{final} links {CA_DROP_INFO}, which links {entry['url']} ({how})"
    return None


# privacy.ca.gov answers scripts with 403; its "Get started with DROP" button, read in a browser:
DROP_BROWSER_VERIFIED = {"links": "https://consumer.drop.privacy.ca.gov/", "date": "2026-10-22"}
# An optout entry whose page is the same as a Part 7 entry already checked (scripts here cannot reach Google's ad pages
# through the house resolver's ad filter): reuse that entry's check, and say so.
SAME_PAGE_AS = {"optout_google_ads": "google_ad_center"}


def privacy_only(c: httpx.Client, today: str) -> int:
    """--privacy: add the Part 7B fields and the optout entries to the bundled catalog without re-checking Part 7."""
    data = json.loads(OUT.read_text(encoding="utf-8"))
    kept, dropped = data["entries"], data.get("dropped", [])
    kept[:] = [e for e in kept if e["kind"] != "optout"]
    dropped[:] = [d for d in dropped if d.get("kind") != "optout"]
    add_optouts(c, kept, dropped, today)
    privacy_pass(c, kept, dropped, today)
    return write(kept, dropped, today, data.get("built", today))


def add_optouts(c: httpx.Client, kept: list[dict], dropped: list[dict], today: str) -> None:
    for cand in OPTOUTS:
        e = {k: v for k, v in cand.items() if v not in (None, [], ()) or k in ("needs", "steps", "requires")}
        alts = e.pop("alt", []) or []
        hit = None
        for u in [e["url"]] + list(alts):
            ok, status, final, reason = check(c, u)
            print(f"{'OK  ' if ok else 'DROP'} {status} {e['id']:30s} {u} -> {final if ok else reason}", flush=True)
            if ok:
                hit = (u, status, final)
                break
        if not hit and OPTOUT_BROWSER_VERIFIED.get(e["id"]):
            v = OPTOUT_BROWSER_VERIFIED[e["id"]]
            e["url"] = v["url"]
            hit = (v["url"], None, v["url"])
            e["checked_how"] = f"in a browser on {v['date']} (bot wall for scripts)"
        twin = next((k for k in kept if k["id"] == SAME_PAGE_AS.get(e["id"])), None)
        if not hit and twin:
            e["url"] = twin["url"]
            hit = (twin["url"], twin.get("http_status"), twin.get("final_url") or twin["url"])
            e["checked_how"] = f"same page as {twin['id']} ({twin.get('checked_how') or 'checked ' + str(twin.get('checked'))})"
        if hit and e["id"] == "optout_ca_drop":
            why = verify_drop(c, e, today)
            if why:
                hit, reason = None, why
        if not hit:
            dropped.append({"id": e["id"], "name": e["name"], "kind": e["kind"], "tried": [e["url"]] + list(alts),
                            "reason": reason, "status": None, "checked": today, "entry": e})
            continue
        e["url"], e["final_url"], e["http_status"], e["checked"] = hit[0], hit[2], hit[1], today
        good_links = []
        for l in e.get("links", []):
            ok, status, final, reason = check(c, l["url"])
            if ok:
                good_links.append({**l, "final_url": final, "checked": today})
        if "links" in e:
            e["links"] = good_links
        kept.append(e)


def write(kept: list[dict], dropped: list[dict], today: str, built: str | None = None) -> int:
    counts: dict[str, int] = {}
    for e in kept:
        counts[e["kind"]] = counts.get(e["kind"], 0) + 1
    out = {"version": 2, "built": built or today, "privacy_checked": today, "user_agent": UA,
           "note": "Remediation pages checked at build time (HEAD/GET, redirects followed, 10 s); only 2xx/3xx kept. "
                   "Entries citing 'ariacodez.ai guide' follow the owner's OSINT tutorial; every entry cites the tool's own site. "
                   "Broker privacy_email addresses were read from each broker's own privacy page (privacy_email_source).",
           "counts": counts, "entries": kept, "dropped": dropped}
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print("kept", len(kept), counts, "dropped", len(dropped), [d["id"] for d in dropped])
    print("privacy emails:", {e["id"]: e.get("privacy_email") for e in kept if e["kind"] == "broker"})
    return 0


def main() -> int:
    today = dt.date.today().isoformat()
    kept, dropped = [], []
    with httpx.Client(follow_redirects=True, timeout=10, headers=HEADERS) as c:
        if "--privacy" in sys.argv[1:]:
            return privacy_only(c, today)
        for cand in CANDIDATES:
            e = {k: v for k, v in cand.items() if v not in (None, [], ()) or k in ("needs", "steps")}
            alts = e.pop("optout_alternatives", []) or []
            alts_url = e.pop("alt", []) or []
            main_key = "optout_url" if e.get("optout_url") else "url"
            tried = [e[main_key]] + list(alts if main_key == "optout_url" else alts_url)
            hit = None
            for u in tried:
                ok, status, final, reason = check(c, u, relevant=(RELEVANT_DELETE if e["id"].startswith("delete_")
                                                     else RELEVANT if e["kind"] == "broker" else None))
                print(f"{'OK  ' if ok else 'DROP'} {status} {e['id']:30s} {u} -> {final if ok else reason}", flush=True)
                if ok:
                    hit = (u, status, final)
                    break
            if not hit and BROWSER_VERIFIED.get(e["id"]):
                # a bot wall (403 / challenge) answers scripts but a person gets the real page: checked by hand
                hit = (BROWSER_VERIFIED[e["id"]]["url"], None, BROWSER_VERIFIED[e["id"]]["url"])
                e["checked_how"] = f"in a browser on {BROWSER_VERIFIED[e['id']]['date']} (bot wall for scripts)"
            if not hit:
                dropped.append({"id": e["id"], "name": e["name"], "kind": e["kind"], "tried": tried,
                                "reason": reason, "status": status, "checked": today,
                                "entry": {**e, main_key: tried[0]}})
                continue
            if e.get("search_url_template"):          # what the pre-filled link really needs, read from its placeholders
                e["needs"] = needs_of(e["search_url_template"])
            e[main_key] = hit[0]
            e["final_url"], e["http_status"], e["checked"] = hit[2], hit[1], today
            good_links = []
            for l in e.get("links", []):
                ok, status, final, reason = check(c, l["url"])
                print(f"{'  ok' if ok else '  drop'} {status} link {l['url']}", flush=True)
                if ok:
                    good_links.append({**l, "final_url": final, "checked": today})
            if "links" in e:
                e["links"] = good_links
            kept.append(e)
        add_optouts(c, kept, dropped, today)
        privacy_pass(c, kept, dropped, today)
    return write(kept, dropped, today)


if __name__ == "__main__":
    sys.exit(main())
