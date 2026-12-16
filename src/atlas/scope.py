"""Organisation selection shared by orchestration, reports and exports."""


def organization_ids(connection, organization=None, include_children=False):
    if organization is None:
        return {r[0] for r in connection.execute("SELECT id FROM organizations")}
    if not connection.execute("SELECT 1 FROM organizations WHERE id=?", (organization,)).fetchone():
        raise ValueError("Unknown organization")
    if not include_children:
        return {organization}
    return {
        r[0]
        for r in connection.execute(
            "WITH RECURSIVE units(id) AS (SELECT ? UNION SELECT r.child_id "
            "FROM organization_relations r JOIN units u ON r.parent_id=u.id "
            "WHERE r.relation='part_of') "
            "SELECT id FROM units",
            (organization,),
        )
    }


def scoped_entities(connection, organizations, *, included=False):
    result = set()
    for row in connection.execute(
        "SELECT m.entity_id,s.organization_id,p.scope_status FROM source_entity_mappings m "
        "JOIN candidates c ON c.id=m.candidate_id JOIN sources s ON s.id=c.source_id "
        "LEFT JOIN processing_state p ON p.candidate_id=c.id "
        "AND p.organization_id=s.organization_id"
    ):
        if row["organization_id"] in organizations and (
            not included or row["scope_status"] == "included"
        ):
            result.add(row["entity_id"])
    return result
