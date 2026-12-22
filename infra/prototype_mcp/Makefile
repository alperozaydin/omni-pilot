# PROTOTYPE, throwaway. Needs .env.local (PROTO_MCP_HOST, PROTO_MCP_ZONE_NAME, PROTO_MCP_ZONE_ID).
include .env.local
export

.PHONY: build diff deploy destroy
build:
	rm -rf build && mkdir build
	uv pip install -q --target build --python-version 3.14 --python-platform aarch64-manylinux_2_28 --only-binary :all: -r server/requirements.txt
	cp server/handler.py build/
	# Lambda can't write .pyc files, and CDK resets timestamps, so ship bytecode that Python doesn't check.
	[ -n "$(NO_PYC)" ] || uv run -q --no-project -p 3.14 python -m compileall -q -j 0 --invalidation-mode unchecked-hash build
	du -sh build
diff: build
	cdk diff
deploy: build
	cdk deploy
destroy:
	cdk destroy
