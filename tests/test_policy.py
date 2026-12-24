import pytest

from countersign.policy import Policy, PolicyError


def write(tmp_path, text):
    path = tmp_path / "policy.toml"
    path.write_text(text)
    return path


def test_a_role_sees_only_the_columns_listed_for_it(policy):
    assert "email" not in policy.role("sales").read["customers"]
    assert "email" in policy.role("finance").read["customers"]


def test_only_roles_marked_approve_can_approve(policy):
    assert policy.role("manager").approve
    assert not policy.role("finance").approve


def test_unknown_role_is_refused(policy):
    with pytest.raises(PolicyError, match="intern"):
        policy.role("intern")


def test_policy_naming_a_table_missing_from_tables_is_refused(tmp_path):
    path = write(tmp_path, '[tables]\ncustomers = "id"\n[roles.a.read]\norders = ["id"]\n')
    with pytest.raises(PolicyError, match="orders"):
        Policy.load(path)


def test_policy_can_never_make_the_row_id_changeable(tmp_path):
    path = write(tmp_path, '[tables]\ncustomers = "id"\n[roles.a.change]\ncustomers = ["id"]\n')
    with pytest.raises(PolicyError, match="id"):
        Policy.load(path)


def test_policy_naming_a_column_the_database_lacks_is_refused(tmp_path, business):
    path = write(tmp_path, '[tables]\ncustomers = "id"\n[roles.a.read]\ncustomers = ["id", "emial"]\n')
    with pytest.raises(PolicyError, match="emial"):
        Policy.load(path).check_against(business)


def test_the_supplied_policy_fits_the_sample_database(policy, business):
    policy.check_against(business)


def test_a_misspelt_setting_is_refused_rather_than_ignored(tmp_path):
    path = write(tmp_path, '[tables]\ncustomers = "id"\n[approval]\nown_request = true\n')
    with pytest.raises(PolicyError, match="own_request"):
        Policy.load(path)


def test_a_role_must_be_able_to_read_what_it_changes(tmp_path):
    path = write(tmp_path, '[tables]\ncustomers = "id"\n[roles.a.read]\ncustomers = ["id"]\n'
                           '[roles.a.change]\ncustomers = ["phone"]\n')
    with pytest.raises(PolicyError, match="phone"):
        Policy.load(path)
