#!/bin/bash
# Records with Nsight Systems what the GPU does, with 1, 24 and 128 customers. Runs on the GPU pod.
# Look at the files work/nsight/*.nsys-rep with the Nsight Systems app on your own computer.
mkdir -p /root/work/nsight; rm -f /root/work/nsight/*
export VLLM_WORKER_MULTIPROC_METHOD=spawn
WATCH="nsys profile --trace=cuda,nvtx,osrt --sample=none --cpuctxsw=none --trace-fork-before-exec=true --cuda-graph-trace=node --capture-range=cudaProfilerApi --capture-range-end=repeat -o /root/work/nsight/record" \
  bash /workspace/serve.sh "$@" --profiler-config.profiler cuda
until curl -s -m 2 http://127.0.0.1:8000/v1/models | grep -q "$2"; do sleep 3; pgrep -f "[v]llm serve" > /dev/null || { echo "vLLM stopped"; tail -5 /root/log/vllm.txt; exit 1; }; done
cd /root/work
for customers in 1 24 128; do
  ../serve/bin/python load.py examples.jsonl "$2" $customers 14 &
  sleep 9 # let it get going
  curl -s -X POST http://127.0.0.1:8000/start_profile; sleep 2; curl -s -X POST http://127.0.0.1:8000/stop_profile
  wait
  sleep 6 # Nsight writes its file
done
ls -la /root/work/nsight
