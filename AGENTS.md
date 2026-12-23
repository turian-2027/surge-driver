# surge-driver agent notes

- [README.md](README.md) says what the tool does and how to use it.
- The plug-in tests need Linux with Surge XT 1.4.0 installed. GitHub Actions is the test machine: push a branch and read the run's summary.
- `make verify` runs the linters, the type checker and every test. `make help` lists the targets.
- To rely on an effect being repeatable, add it to [tests/repeatable_effects.json](tests/repeatable_effects.json) under each isolation, with the names of the settings that repeat. The names are the ones in the "Settings" column of the test results. From then on, those renders fail the tests if their bytes change or the effect is not heard.

## Rule

- Discuss only this project and its issues here.
