part of 'runner_mouse_test.dart';

const lineEnd = 700;
const second = Duration.microsecondsPerSecond;

class Motion {
  final clock = Stopwatch()..start();
  final points = <(int, int)>[];

  void sample(int x) => points.add((clock.elapsedMicroseconds, x));

  int report(int hz, String source) {
    final gaps = <int>[];
    final steps = <int>[];
    var (time, x) = points.first;
    for (final (timestamp, pos) in points.skip(1)) {
      if (pos == x) continue;
      gaps.add(timestamp - time);
      steps.add(pos - x);
      time = timestamp;
      x = pos;
    }
    gaps.sort();
    steps.sort();
    int p(int percentile) => gaps[(gaps.length * percentile / 100).ceil() - 1];
    int above(int fps) => gaps.where((us) => us * fps > second).length;
    print(
        'MOUSE hz=$hz $source samples=${points.length} changes=${steps.length} '
        'gapUs p50=${p(50)} p95=${p(95)} p99=${p(99)} max=${gaps.last} '
        'over8.33ms=${above(120)} over16.67ms=${above(60)} '
        'stepPx min=${steps.first} max=${steps.last} '
        'firstX=${points.first.$2} lastX=${points.last.$2}');
    final end = source == 'cursor' ? hostX(lineEnd) : lineEnd;
    expect(points.last.$2, closeTo(end, tolerance));
    return steps.first;
  }
}

Future<int> straightDrag(Listener input, Sender sender, int hz) async {
  input.onPointerHover!(PointerHoverEvent(
      kind: PointerDeviceKind.mouse, position: point(dragStart)));
  await Future<void>.delayed(settle);
  final offset = trace.readAsLinesSync().length;
  List<String> lines() => trace.readAsLinesSync().skip(offset).toList();
  void move(int x) => input.onPointerMove!(PointerMoveEvent(
      kind: PointerDeviceKind.mouse,
      buttons: kPrimaryMouseButton,
      position: point(x)));
  move(dragStart);
  await waitUntil(() => lines().any((s) => s.startsWith('down ')), 'no down');
  final sent = Motion();
  sender.motion = sent;
  final source = Motion();
  for (var i = 0; i < hz; i++) {
    while (source.clock.elapsedMicroseconds < i * second ~/ hz) {
      await Future<void>.delayed(Duration.zero);
    }
    final x = dragStart + ((i + 1) * (lineEnd - dragStart) ~/ hz);
    source.sample(x);
    move(x);
  }
  input.onPointerUp!(
      PointerUpEvent(kind: PointerDeviceKind.mouse, position: point(lineEnd)));
  final tail = Stopwatch()..start();
  await waitUntil(() => lines().any((s) => s.startsWith('up ')), 'no up');
  tail.stop();
  await Future<void>.delayed(settle);
  // The last send can be waiting for a bridge call when the listener returns.
  sender.motion = null;
  final events = lines();
  final up = events.singleWhere((s) => s.startsWith('up '));
  print(
      'MOUSE hz=$hz releaseTailMs=${tail.elapsedMilliseconds} upX=${up.split(' ').last}');
  expect(source.report(hz, 'input'), greaterThan(0));
  expect(sent.report(hz, 'sent'), greaterThan(0));
  final minimumStep = observeLine(hz, events);
  expect(int.parse(up.split(' ').last), closeTo(hostX(lineEnd), tolerance));
  expect(events.last, up);
  if (fixed) expect(tail.elapsed, lessThan(releaseBudget));
  return minimumStep;
}

int observeLine(int hz, List<String> events) {
  final observed = Motion();
  final start = events.indexWhere((s) => s.startsWith('down '));
  expect(start, greaterThanOrEqualTo(0));
  for (final line in events.skip(start)) {
    if (!line.startsWith('move ')) continue;
    final fields = line.split(' ');
    final time = Platform.isLinux
        ? int.parse(fields[1])
        : (double.parse(fields[1]) * second).round();
    observed.points.add((time, int.parse(fields.last)));
  }
  return observed.report(hz, Platform.isLinux ? 'evdev' : 'cursor');
}
