#!/bin/bash
# Two copies of our trained 20b, each on its own GPU, and Dynamo in front of them. Runs on the pod with 2 GPUs.
#
#   bash dynamo.sh workers        starts the two copies (about 2 minutes)
#   bash dynamo.sh front kv           Dynamo sends a conversation to the GPU that knows it already
#   bash dynamo.sh front round-robin  the simple way: GPU 1, GPU 2, GPU 1, ...
#
#   bash dynamo.sh ready          waits, and checks that both GPUs really answer
#
# The questions go to port 8000, only on the pod itself. No etcd and no NATS: on one computer, a folder is enough.
cd /root; mkdir -p log; export PATH=/root/dynamo/bin:$PATH
export DYN_DISCOVERY_BACKEND=file DYN_FILE_KV=/root/dynamo-phone-book DYN_EVENT_PLANE=zmq

stop() { pkill -f "$1"; for i in $(seq 25); do pgrep -f "$1" > /dev/null || return 0; sleep 1; done; pkill -9 -f "$1"; }

case $1 in
workers)
  stop "[d]ynamo.frontend"; stop "[d]ynamo.vllm"; pkill -9 -f "[V]LLM::"; rm -rf "$DYN_FILE_KV"; sleep 2
  python work/make_template.py models/gpt-oss-20b-trained/chat_template.jinja work/template.jinja || exit 1
  for gpu in 0 1; do
    CUDA_VISIBLE_DEVICES=$gpu DYN_SYSTEM_PORT=910$((gpu + 1)) nohup python -m dynamo.vllm \
      --model /root/models/gpt-oss-20b-trained --served-model-name trained --max-model-len 16384 \
      --dyn-tool-call-parser harmony --dyn-reasoning-parser gpt_oss --custom-jinja-template /root/work/template.jinja \
      --speculative-config '{"model": "/root/models/helper-eagle3", "num_speculative_tokens": 3, "method": "eagle3"}' \
      --kv-events-config "{\"publisher\": \"zmq\", \"topic\": \"kv-events\", \"endpoint\": \"tcp://*:2008$gpu\", \"enable_kv_cache_events\": true}" \
      > log/worker$gpu.txt 2>&1 &
  done
  ;;
front)
  stop "[d]ynamo.frontend"
  nohup python -m dynamo.frontend --http-host 127.0.0.1 --http-port 8000 --router-mode "$2" > log/front.txt 2>&1 &
  ;;
ready)
  # Both copies must be there, AND Dynamo must accept both. It silently leaves out a copy that looks different
  # (that happened when port 8081 was taken by Runpod's nginx). Then only one GPU works, and nobody notices.
  for i in $(seq 75); do
    asked() { curl -s -m 20 http://127.0.0.1:8000/v1/chat/completions -H "Content-Type: application/json" -d '{"model": "trained", "max_tokens": 5, "messages": [{"role": "user", "content": "hi '$RANDOM'"}]}' > /dev/null; }
    if [ "$(ls "$DYN_FILE_KV/v1/instances" 2> /dev/null | grep -c Fgenerate)" = 2 ] && curl -s -m 2 http://127.0.0.1:8000/v1/models | grep -q trained; then
      if grep -aq "Rejected incompatible" log/front.txt; then echo "Dynamo rejected a copy:"; grep -a "Rejected incompatible" log/front.txt | cut -c1-200; exit 1; fi
      for n in $(seq 12); do asked & done; wait
      used=0; for port in 9101 9102; do curl -s "http://127.0.0.1:$port/metrics" | grep -a "^vllm:request_success_total" | awk '{n += $2} END {exit !(n > 0)}' && used=$((used + 1)); done
      echo "READY: $used of 2 GPUs answer"; [ $used = 2 ]; exit
    fi
    sleep 3
  done
  echo "Not ready"; exit 1
  ;;
esac
