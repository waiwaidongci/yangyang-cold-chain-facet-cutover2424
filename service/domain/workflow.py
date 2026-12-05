"""Register cold chain facet cutover business actions."""
from . import facets, tenders, carrier_capacity, tender_search, release_proofs


def configure(db):
    facets.configure(db)
    tenders.configure(db)
    carrier_capacity.configure(db)
    release_proofs.configure(db)
    tender_search.configure(db)
    tenders.configure_facets(db)


ACTIONS = {
    "stage-facets": facets.stage_indexed,
    "activate-facets": facets.activate,
    "facet-policy": facets.read,
    "facet-timeline": facets.timeline,
    "facet-diff": facets.differing_keys,
    "index-tender": tenders.ingest_indexed,
    "get-tender": tenders.read,
    "tender-revisions": tenders.history,
    "tender-quarantine": tenders.exclusions,
    "declare-carrier": carrier_capacity.publish,
    "carrier-status": carrier_capacity.read,
    "carrier-history": carrier_capacity.history,
    "carrier-coverage": carrier_capacity.inspect,
    "search-tenders": tender_search.search,
    "explain-tender": tender_search.explain,
    "compare-cutovers": tender_search.compare,
    "issue-release-proof": release_proofs.issue,
    "release-proof-status": release_proofs.status,
    "revoke-release-proof": release_proofs.cancel,
    "release-proof-history": release_proofs.history,
    "audit-corridor": carrier_capacity.corridor_audit,
    "facet-counts": tender_search.facet_counts,
}
REPLAY_ACTIONS = ('stage-facets', 'activate-facets', 'index-tender', 'declare-carrier')
