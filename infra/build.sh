#!/usr/bin/env bash
# Builds the package of each function for Linux ARM, without Docker: <folder>/ingest and <folder>/server.
# Lambda can't store compiled files and CDK resets file dates, so compiled code ships with unchecked hashes.
#
# Each package lists the modules of ours it holds. With the whole omni_pilot_cloud package in both, every change to a
# tool would show up as a change to ingest in `make infra-diff`. infra/tests/test_build.py checks that each list is
# exactly what its function imports, so a new import in a module fails the test until the list here has it too.
set -euo pipefail
cd "$(dirname "$0")/.."
folder=${1:-infra/build}
requirements=$(mktemp)
trap 'rm -f "$requirements"' EXIT

# build NAME MODULE...: NAME is the dependency group and the folder of the package, MODULE a file or folder below src/,
# without `.py`.
build() {
    local name=$1 out="$folder/$1"
    shift
    rm -rf "$out"
    mkdir -p "$out"
    uv export -q --locked --only-group "$name" --no-emit-project -o "$requirements"
    uv pip install -q --target "$out" --python-version 3.14 --python-platform aarch64-manylinux_2_28 \
        --only-binary :all: --no-deps --require-hashes -r "$requirements"
    rm -rf "$out/bin" "$out/.lock"
    for module in "$@"; do
        mkdir -p "$out/$(dirname "$module")"
        if [ -d "src/$module" ]; then
            rsync -a --exclude __pycache__ "src/$module" "$out/$(dirname "$module")/"
        else
            cp "src/$module.py" "$out/$module.py"
        fi
    done
    uv run -q --no-project -p 3.14 python -m compileall -q -j 0 --invalidation-mode unchecked-hash \
        -s "$out" -p /var/task "$out"
}

mkdir -p "$folder"
build ingest omni_pilot/{__init__,macrofactor,analysis_inputs,analyzer,matcher,custom_foods,food_db_merge,config,enricher,food_entries,parser,translator} \
    omni_pilot_cloud/{__init__,days,errors,store,logs,workout_file,workout_links,export_file,deletions,archiver,health_index,nutrition_index,strength_index,export_index,aliases,config_files,food_catalog,food_lookup,indexer,jobs,repair,open_problems,food_problems,problems,email_text,ingest_check,micronutrients,shown_figures,full_analysis,analyze_job,handler}
build server omni_pilot/{__init__,analysis_inputs,analyzer,matcher} \
    omni_pilot_cloud/{__init__,days,errors,store,logs,open_problems,workout_file,workout_links,health_index,micronutrients,shown_figures,server}
