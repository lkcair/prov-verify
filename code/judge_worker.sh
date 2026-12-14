#!/bin/sh
T=$(grep LAB_BRIDGE_TOKEN /opt/lab-lab/lab.env | cut -d= -f2-)
for f in $(ls lab-*.text.json lab-*.provenance.json | grep -v reply); do
  o=${f%.json}.reply.json
  [ -s "$o" ] && continue
  mkdir "lock.$f" 2>/dev/null || continue
  curl -s -m 1200 -X POST http://127.0.0.1:4025/v1/complete -H "Authorization: Bearer $T" -H "Content-Type: application/json" --data-binary @$f -o $o.tmp -w "%{http_code}" && mv $o.tmp $o
  echo " $f"
done
echo done
