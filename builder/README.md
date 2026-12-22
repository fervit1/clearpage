# Filter list builder

Every Monday the GitHub Action `.github/workflows/update-lists.yml`:

1. downloads EasyList, EasyPrivacy, Fanboy's Annoyance List, NoCoin and the
   regional lists, and converts them for Safari (`Tools/build_rules.py`, with
   ClearPage's own rules from `Rules/sources/`);
2. checks them (`check_lists.py`): checksums, no list shrinking by more than
   30%, every Safari blocker under 150,000 rules;
3. compiles them with Safari's engine (`validate.swift`);
4. if all of this passes and something changed, publishes them in `lists/`.

If a step fails nothing is published: the apps keep the lists they have, and
GitHub sends an email. Run it by hand from the Actions tab › Update filter
lists › Run workflow.

`Tools/build_rules.py` and `Rules/sources/` are copies of the ones in the
ClearPage app project: copy them here again after changing them there.
