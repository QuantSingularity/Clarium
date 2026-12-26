## CI/CD Pipeline

`workflows/cicd.yml` runs on pushes and pull requests to `main` and `develop`,
and on `v*` tags.

| Job        | What it does                                                       |
| ---------- | ------------------------------------------------------------------ |
| lint       | Formatting, shell, Dockerfiles, workflows and alert rule tests     |
| backend    | Tests on SQLite and PostgreSQL, 85% coverage gate, migration test  |
| frontend   | Dashboard tests and build                                          |
| security   | Dependency audit, dependency review, secret scan and CodeQL        |
| images     | Builds both images and blocks on fixable high or critical findings |
| smoke-test | Starts the stack with monitoring and runs `scripts/smoke_test.sh`  |
| ci-success | Single status to require in branch protection                      |

Every Monday the dependency audit, secret scan and CodeQL run on their own.

### Repository settings

- Require the **CI success** check before merging into `main`.
- Enable the dependency graph, which dependency review needs.
- If CodeQL "default setup" is enabled, turn it off so it does not conflict.

There is no publish or deployment job: delivery ends with tested images.
