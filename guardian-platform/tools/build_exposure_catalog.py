"""Build guardian/guardian/guardian_features/data/exposure_catalog.json (Part 7 "My exposure").

Every candidate's remediation page (its opt-out page, or its own url when it has no separate opt-out page) and
every extra link is fetched once here — HEAD, then GET when HEAD is not answered, redirects followed, 10 s — with
an honest User-Agent. Only pages that answer 2xx/3xx are kept; the final URL and the date checked are recorded.
A page that answers 403/404/5xx or does not answer is dropped and listed under "dropped" with the reason, so the
owner can see it and add it back through POST /api/admin/exposure/catalog if the page works in a browser
(people-search sites often block anything that is not a browser; Guardian never works around that).

    E:\\Guardian\\sentinel\\venv\\Scripts\\python.exe tools\\build_exposure_catalog.py          (needs the network)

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


def main() -> int:
    today = dt.date.today().isoformat()
    kept, dropped = [], []
    with httpx.Client(follow_redirects=True, timeout=10, headers=HEADERS) as c:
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
    counts: dict[str, int] = {}
    for e in kept:
        counts[e["kind"]] = counts.get(e["kind"], 0) + 1
    out = {"version": 1, "built": today, "user_agent": UA,
           "note": "Remediation pages checked at build time (HEAD/GET, redirects followed, 10 s); only 2xx/3xx kept. "
                   "Entries citing 'ariacodez.ai guide' follow the owner's OSINT tutorial; every entry cites the tool's own site.",
           "counts": counts, "entries": kept, "dropped": dropped}
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print("kept", len(kept), counts, "dropped", len(dropped), [d["id"] for d in dropped])
    return 0


if __name__ == "__main__":
    sys.exit(main())
