"""Operator URL encoding: read stdin, never place credentials in process arguments."""
import sys
from urllib.parse import quote


def main():
    print(quote(sys.stdin.readline().rstrip('\n'), safe=''))


if __name__ == '__main__':
    main()
