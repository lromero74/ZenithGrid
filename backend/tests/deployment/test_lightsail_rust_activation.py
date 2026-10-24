"""Guards for Rust activation on Lightsail's native systemd units."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
ACTIVATOR = ROOT / "deployment" / "lightsail" / "activate-rust-release.sh"
SHIPPER = ROOT / "deployment" / "rust" / "ship-rust-lightsail.sh"


def test_lightsail_activator_uses_native_rust_web_unit_only():
    script = ACTIVATOR.read_text()

    assert "systemctl restart zenithgrid-rs.service" in script
    assert "systemctl --user" not in script
    assert "distrobox" not in script
    assert "zenithgrid-trader.service" not in script
    assert "zenithgrid-stream-rs.service" not in script
    assert "systemctl restart nginx" not in script
    assert "systemctl reload nginx" in script
    assert "nginx -t" in script


def test_lightsail_activator_checks_brand_image_and_rolls_back_on_failure():
    script = ACTIVATOR.read_text()

    assert "--rollback" in script
    assert "previous" in script
    assert "/api/brand" in script
    assert "/api/brand/images/" in script
    assert "loginBackground" in script


def test_lightsail_shipper_requires_explicit_host_and_uses_native_activator():
    script = SHIPPER.read_text()

    assert "SSH_TARGET must be set explicitly" in script
    assert "activate-rust-release.sh" in script
    assert "ship-rust-lightsail.sh" in script
    assert "systemctl --user" not in script
    assert "zenithgrid-trader.service" not in script


def test_lightsail_shipper_generates_and_checksums_the_nginx_route_map():
    script = SHIPPER.read_text()

    assert "nginx_rust_map.py" in script
    assert "rust-routes.conf" in script
    assert "route_ledger.json rust-routes.conf" in script
    assert 'REMOTE_RELEASE_DIR="ZenithGrid-rs/releases/$TAG"' in script
    assert 'REMOTE_STAGE_DIR="ZenithGrid-rs/releases/.${TAG}-staging-$$"' in script
    assert "if [ -e ~/$REMOTE_RELEASE_DIR ] || [ -L ~/$REMOTE_RELEASE_DIR ]" in script
    assert "mv -nT ~/$REMOTE_STAGE_DIR ~/$REMOTE_RELEASE_DIR" in script
    assert 'rsync -az --delete "$STAGE/" "$SSH_TARGET:$REMOTE_STAGE_DIR/"' in script
    assert 'rsync -az --delete "$STAGE/" "$SSH_TARGET:$REMOTE_RELEASE_DIR/"' not in script
    assert "already exists; refusing to overwrite" in script


def test_lightsail_activator_installs_route_map_with_nginx_rollback():
    script = ACTIVATOR.read_text()

    assert "ZENITH_NGINX_RUST_MAP" in script
    assert "${NGINX_RUST_MAP}.prev" in script
    assert "nginx -t" in script
    assert "systemctl reload nginx" in script


def test_brand_image_gate_is_opt_in_and_rust_base_is_configurable():
    script = ACTIVATOR.read_text()

    assert "ZENITH_RUST_BASE_URL" in script
    assert "--require-brand-image" in script
    assert '"http://127.0.0.1:8200${image_path}"' not in script


def test_lightsail_activator_verifies_brand_routes_through_local_nginx():
    script = ACTIVATOR.read_text()

    assert "nginx_route_is_rust" in script
    assert "x-zenith-backend" in script
    assert "--connect-to" in script
