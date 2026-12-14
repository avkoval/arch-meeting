# arch-meeting's own tasks. `just` lists them.

default:
    @just --list

# the em-browser live reviewer of model/event-model.yaml (the first unfinished review); e.g. `just review --open`
review *args:
    em-browser review --verbose {{args}}

# write the offline HTML browser of the model (model/event-model.html)
model *args:
    em-browser model/event-model.yaml {{args}}

# which scenarios of the model have a passing test; e.g. `just model-check --slices id,id`
model-check *args:
    uv run --group dev python -m dev.model_check {{args}}

# the test suite
test *args:
    uv run --group dev pytest {{args}}
