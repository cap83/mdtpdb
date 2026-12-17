# Refactoring principles

## Main rule

When adding functionality, inspect the classes and modules it touches. If a
class gains a new responsibility, do not postpone the split: move the new
responsibility into a service, mixin or helper as part of the same change.

Refactoring is part of feature work, not a separate project for later.

## How to split code

- A class has one primary responsibility. The main domain class is a thin
  facade that delegates to focused services.
- Put new responsibilities into a new service/mixin/helper rather than growing
  an already large class.
- A mixin is appropriate when behaviour needs the connection/server state. If
  dependencies can be explicit, prefer a standalone service.
- Group modules by domain. Keep main classes at package top level, mixins in
  `mixins/`, and shared helpers separately.
- Do not create folders just for the sake of folders. A subpackage is useful
  when there are several files of one responsibility or a clear domain boundary.

## Safety

- A refactoring commit does not change behaviour. If a behaviour change and code
  movement are both needed, split them into separate commits.
- Use `git mv`, update imports, tests and documentation, and remove old paths
  instead of leaving dead compatibility modules. Keep a shim only for an
  explicit external contract.
- Before moving code, lock the existing behaviour with characterization tests
  or existing unit tests. After the move, run unit tests and, when the server
  or protocol is involved, self-started integration/smoke checks.
- A bug found during refactoring gets its own small fix commit and a regression
  check.
- Do not hide durability/fsync/transaction semantic changes inside a refactor.
- Preserve public entry points and CLI: package imports, `python -m ...`, and
  Docker/documentation commands.

## Checklist after adding functionality

1. Inspect touched classes: size, responsibilities, dependencies.
2. If a new responsibility appeared, extract it into a service/mixin/helper.
3. Add or update tests for the new behaviour.
4. Run unit tests and relevant integration/smoke tests.
5. Update architecture references and notes.
6. If the refactor can be separated from the behaviour change, make it a
   separate, clearly described commit.

## Related documents

- [Architecture](arch.md)
- [Building from source](building-from-source.md)
