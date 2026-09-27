# Sourced helper: which systemd user unit(s) own the ZenithGrid stack on fedora.
# The per-service layout (docs/MODULAR_SERVICES.md stage A) is active when
# zenithgrid.target is enabled; otherwise the combined zenithgrid-local.service.
zenithgrid_stack_unit() {
    if systemctl --user is-enabled --quiet zenithgrid.target 2>/dev/null; then
        echo zenithgrid.target
    else
        echo zenithgrid-local.service
    fi
}
