"""The C++ claim bridge's Python helpers (build_bridge.py, contract_json.py; the cpp-rewrite plan's CPP-B).

Nothing imports this package: each helper is run as a script or loaded by its file. It exists so mypy, given sdv/cpp as a
directory beside sdv/ctlcpp, names the helpers bridge.build_bridge and bridge.contract_json (sdv/ctlcpp has a
contract_json.py of its own: two top-level modules of one name are a duplicate module to mypy).
"""
