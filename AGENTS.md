# surge-driver agent notes

- [README.md](README.md) says what the tool does and how to use it.
- The plug-in tests need Linux with Surge XT 1.4.0 installed. GitHub Actions is the test machine: push a branch and read the run's summary.
- `make verify` runs the linters, the type checker and every test. `make help` lists the targets.
- To rely on an effect being repeatable, add its name to [tests/repeatable_effects.json](tests/repeatable_effects.json). From then on, a change in its bytes fails the tests.

## Rule

- Discuss only this project and its issues here.
