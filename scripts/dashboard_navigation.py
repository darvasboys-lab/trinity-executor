"""Generate a separate dashboard navigation overlay, never edit the active TM release."""
import argparse
from pathlib import Path

ANCHOR = "titles.forEach((t,i)=>{const b=button(t,i);buttons.push(b);nav.append(b);b.onclick=()=>go(groups[i][0])})"
ADDITION = """
// Trinity Executor integration: same-origin navigation, independent backend.
const executorLink=button('Executor',0);
executorLink.querySelector('path').setAttribute('d','M13 2 3 14h8l-1 8 11-12h-8z');
executorLink.onclick=()=>location.assign('/executor/');
nav.append(executorLink);
"""

def overlay(source):
    if source.count(ANCHOR) != 1 or "const executorLink=" in source:
        raise ValueError("Unsupported dashboard navigation version; review before deploying")
    return source.replace(ANCHOR, ANCHOR + ADDITION, 1)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    if args.source.resolve()==args.output.resolve() or args.output.exists():
        parser.error("Use a new separate output file")
    args.output.write_text(overlay(args.source.read_text(encoding="utf-8")),encoding="utf-8")
    print("Executor navigation overlay generated")

if __name__=="__main__":
    main()
