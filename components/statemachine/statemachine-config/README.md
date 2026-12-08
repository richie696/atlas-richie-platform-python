# atlas-richie-statemachine-config

Load one definition per UTF-8 `.json`, `.yaml`, or `.yml` file into
`StateMachineModel`. For YAML, install `atlas-richie-statemachine-config[yaml]`.

```yaml
name: approvals
initial_state: pending
states:
  - name: pending
  - name: approved
    type: FINAL
transitions:
  - name: approve
    from_state: pending
    to_state: approved
    event: approve
    condition: can_approve
    action: record_approval
```

```python
from atlas_richie.statemachine_config import load_definition
from atlas_richie.statemachine_core import StateMachineEngine

engine = StateMachineEngine()
engine.register(
    load_definition(
        "approvals.yaml",
        conditions={"can_approve": can_approve},
        actions={"record_approval": record_approval},
    )
)
```

Conditions and actions refer to callables supplied by the application.
Each outcome is validated before the loader returns a model. Invalid fields,
unknown state references and undeclared callback names raise `DefinitionError`.
Set `from_state: null` to allow a transition from any state. The optional
transition `priority` and `attributes` use the same semantics as the Python model.
