from mdtpdb.runtime.client_address import normalize_client_ip


def test_normalize_client_ip_variants():
    assert normalize_client_ip("127.0.0.1:54321") == "127.0.0.1"
    assert normalize_client_ip("ipv4:10.1.2.3:54321") == "10.1.2.3"
    assert normalize_client_ip("ipv6:[2001:db8::1]:54321") == "2001:db8::1"
    assert normalize_client_ip("2001:db8::1") == "2001:db8::1"
    assert normalize_client_ip("[2001:db8::1]:54321") == "2001:db8::1"
    assert normalize_client_ip(None) == ""
    assert normalize_client_ip("") == ""
