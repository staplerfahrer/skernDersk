import os
import math
import time
import csv
import wmi
import random
import statistics
import sys
import shutil
import subprocess

# bytes per batch
BATCH_BYTES = 10 * 1024 * 1024
OUT_CSV = 'SkernDersk.csv'

def banner():
	print('=== SkernDersk - the Temu® version of ScanDisk® ===')
	print('v0.013 Alpha')
	print()
	print()


def get_device_index():
	print('Listing disk numbers...')
	subprocess.run(['diskpart.exe', '/s', 'diskpart_script.txt'])
	print()
	print()
	# Windows example (admin required)
	device_index = int(input('Scan physical disk number: '))
	return device_index


def prompt_mode():
	print('Choose a test mode:')
	print('  1) Read entire disk')
	print('  2) Write temp file until disk is full, measure throughput, then delete it')

	while True:
		choice = input('Enter 1 or 2: ').strip()
		if choice == '1':
			return 'read'
		if choice == '2':
			return 'write'
		print('Invalid choice.')


def get_device_size_bytes(index: int) -> int:
	wmi_thing = wmi.WMI()
	drive = wmi_thing.Win32_DiskDrive(Index=index)[0]
	size = int(drive.Size)
	print(f'Disk size: {size:,} bytes ({size / (1024**3):.2f} GiB)')
	return size


def scan_disk_batches(device_path: str, device_index: int, batch_bytes: int):
	errors = []
	fd = None

	try:
		try:
			fd = os.open(device_path, os.O_RDONLY | os.O_BINARY)
			total_bytes = get_device_size_bytes(device_index)
		except Exception as e:
			errors.append(
				f'Read setup error at offset 0: {type(e).__name__}: {e}'
			)
			return

		bytes_position = 0

		while bytes_position < total_bytes:
			actual_read_bytes = min(batch_bytes, total_bytes - bytes_position)

			try:
				t0 = time.perf_counter()
				buf = os.read(fd, actual_read_bytes)
				t1 = time.perf_counter()
			except Exception as e:
				errors.append(
					f'Read error at offset {bytes_position:,}: {type(e).__name__}: {e}'
				)
				bytes_position += actual_read_bytes
				continue

			if not buf:
				errors.append(
					f'Read returned 0 bytes at offset {bytes_position:,}.'
				)
				break

			elapsed_ms = (t1 - t0) * 1000.0
			mb = len(buf) / (1024.0 * 1024.0)
			mbps = mb / (elapsed_ms / 1000.0) if elapsed_ms > 0 else float('inf')

			yield {
				'bytes offset': bytes_position,
				'bytes asked': actual_read_bytes,
				'bytes read': len(buf),
				'time ms': round(elapsed_ms, 1),
				'MB/s': round(mbps, 1),
				'total_bytes': total_bytes,
				'errors': errors,
			}

			bytes_position += len(buf)

	finally:
		if fd is not None:
			try:
				os.close(fd)
			except Exception as e:
				errors.append(f'Error closing read handle: {type(e).__name__}: {e}')


def get_free_space_bytes(path='.'):
	return shutil.disk_usage(path).free


def pseudo_random_bytes(size: int) -> bytes:
	return random.randbytes(size)


def scan_write_temp_file(temp_path: str, write_bytes: int):
	errors = []
	parent = os.path.dirname(os.path.abspath(temp_path)) or '.'

	try:
		free_bytes = get_free_space_bytes(parent)
	except Exception as e:
		errors.append(
			f'Write setup error while checking free space for {parent}: {type(e).__name__}: {e}'
		)
		return

	reserve_bytes = max(write_bytes, 64 * 1024 * 1024)
	target_bytes = max(0, free_bytes - reserve_bytes)
	bytes_position = 0
	f = None

	try:
		try:
			f = open(temp_path, 'wb', buffering=0)
		except Exception as e:
			errors.append(
				f'Write setup error opening {temp_path}: {type(e).__name__}: {e}'
			)
			return

		while bytes_position < target_bytes:
			actual_write_bytes = min(write_bytes, target_bytes - bytes_position)

			try:
				data = pseudo_random_bytes(actual_write_bytes)
			except Exception as e:
				errors.append(
					f'Random data generation error at offset {bytes_position:,}: {type(e).__name__}: {e}'
				)
				bytes_position += actual_write_bytes
				continue

			try:
				t0 = time.perf_counter()
				written = f.write(data)
				f.flush()
				os.fsync(f.fileno())
				t1 = time.perf_counter()
			except Exception as e:
				errors.append(
					f'Write error at offset {bytes_position:,}: {type(e).__name__}: {e}'
				)
				bytes_position += actual_write_bytes
				continue

			actual_written = written if written is not None else actual_write_bytes
			if actual_written <= 0:
				errors.append(
					f'Write returned {actual_written} bytes at offset {bytes_position:,}.'
				)
				break

			elapsed_ms = (t1 - t0) * 1000.0
			mb = actual_written / (1024.0 * 1024.0)
			mbps = mb / (elapsed_ms / 1000.0) if elapsed_ms > 0 else float('inf')

			yield {
				'bytes offset': bytes_position,
				'bytes asked': actual_write_bytes,
				'bytes read': actual_written,
				'time ms': round(elapsed_ms, 1),
				'MB/s': round(mbps, 1),
				'total_bytes': target_bytes,
				'errors': errors,
			}

			bytes_position += actual_written

	finally:
		if f is not None:
			try:
				f.close()
			except Exception as e:
				errors.append(f'Error closing temp file: {type(e).__name__}: {e}')
		try:
			if os.path.exists(temp_path):
				os.remove(temp_path)
		except Exception as e:
			errors.append(
				f'Error deleting temp file {temp_path}: {type(e).__name__}: {e}'
			)


def bar(x: float, max_x: float, width: int = 80) -> str:
	bar_len = int((x / max_x) * width) if max_x > 0 else 0
	return ('#' * bar_len) + ('.' * (width - bar_len))


def plot_min_speed_chart(samples, total_bytes, buckets=100, height=10):
	# samples: list of (bytes offset, MB/s). Each column is 1% of the disk,
	# its height is the slowest batch in that bucket relative to the best bucket minimum.
	mins = [None] * buckets
	for offset, mbps in samples:
		i = min(buckets - 1, max(0, int(offset / total_bytes * buckets)))
		if mins[i] is None or mbps < mins[i]:
			mins[i] = mbps

	top = max((m for m in mins if m is not None), default=0)
	if top <= 0:
		return

	heights = [0 if m is None else max(1, math.ceil(m / top * height)) for m in mins]

	print(f'\nMinimum speed per 1% of disk (full height = {top:,.1f} MB/s):')
	for level in range(height, 0, -1):
		print('|' + ''.join('#' if h >= level else ' ' for h in heights) + '|')
	print('+' + '-' * buckets + '+')
	print('0%' + ' ' * (buckets - 3) + '100%')


def run_scan(rows):
	with open(OUT_CSV, 'w', newline='') as f:
		writer = csv.DictWriter(
			f,
			fieldnames=[
				'bytes offset',
				'bytes asked',
				'bytes read',
				'time ms',
				'MB/s',
			],
			delimiter=',',
		)
		writer.writeheader()

		count = 0
		slowest = None
		fastest = None
		max_x = 0.0
		speeds = []
		samples = []
		chart_total_bytes = 0
		run_mean = 0.0
		run_m2 = 0.0
		run_stddev = 0.0
		first_draw = True
		errors = []

		try:
			for row in rows:
				writer.writerow({k: row[k] for k in ['bytes offset', 'bytes asked', 'bytes read', 'time ms', 'MB/s']})
				count += 1
				speeds.append(row['MB/s'])
				samples.append((row['bytes offset'], row['MB/s']))
				chart_total_bytes = row['total_bytes']
				errors = row.get('errors', errors)

				# running standard deviation (Welford's algorithm)
				delta = row['MB/s'] - run_mean
				run_mean += delta / count
				run_m2 += delta * (row['MB/s'] - run_mean)
				run_stddev = (run_m2 / (count - 1)) ** 0.5 if count > 1 else 0.0

				if slowest is None or row['time ms'] > slowest['time ms']:
					slowest = row
				if fastest is None or row['MB/s'] > fastest['MB/s']:
					fastest = row

				max_x = max(row['MB/s'], max_x)

				total_bytes = row['total_bytes'] if row['total_bytes'] > 0 else 1
				progress = (row['bytes offset'] + row['bytes read']) / total_bytes
				progress = max(0.0, min(progress, 1.0))
				percent = progress * 100

				line1 = (
					f'batch {count}'
					f'	offset {row["bytes offset"]:,}'
					f'	{row["time ms"]:,.1f} ms'
					f'	{row["MB/s"]:,.1f} MB/s'
					f'	stddev {run_stddev:,.1f} MB/s'
				)

				line2 = bar(row['MB/s'], max_x)

				pbar_len = int(progress * 80)
				line3 = ('=' * pbar_len) + (' ' * (80 - pbar_len)) + f' {percent:6.1f}%'

				if not first_draw:
					sys.stdout.write(chr(27)+'[3F')
					sys.stdout.write(chr(27)+'[0J')
				else:
					first_draw = False

				print(line1)
				print(line2)
				print(line3)
		except Exception as e:
			errors.append(f'Unexpected scan error: {type(e).__name__}: {e}')

	print(f'Done. Wrote: {OUT_CSV}')
	if not speeds:
		print('\nNo successful batches were recorded.')
	else:
		avg_speed = statistics.mean(speeds)
		stddev_speed = statistics.stdev(speeds) if len(speeds) > 1 else 0.0

		print('\nSummary stats:')
		if fastest:
			print(
				'Fastest batch:'
				f'	offset {fastest["bytes offset"]:,} bytes,'
				f'	speed {fastest["MB/s"]:,.1f} MB/s,'
				f'	time {fastest["time ms"]:,.1f} ms'
			)
		if slowest:
			print(
				'Slowest batch:'
				f'	offset {slowest["bytes offset"]:,} bytes,'
				f'	speed {slowest["MB/s"]:,.1f} MB/s,'
				f'	time {slowest["time ms"]:,.1f} ms'
			)
		print(f'Average MB/s:	{avg_speed:,.1f}')
		print(f'Standard deviation MB/s:	{stddev_speed:,.1f}')

		if chart_total_bytes > 0:
			plot_min_speed_chart(samples, chart_total_bytes)

	print('\nErrors:')
	if errors:
		for i, err in enumerate(errors, 1):
			print(f'{i}. {err}')
	else:
		print('None.')


def main():
	banner()
	device_index = get_device_index()
	mode = prompt_mode()

	if mode == 'read':
		device_path = f'\\\\.\\PhysicalDrive{device_index}'
		print(f'Reading entire disk: {device_path}')
		run_scan(scan_disk_batches(device_path, device_index, BATCH_BYTES))
	else:
		temp_path = input('Temp file path [c:\\temp\\disk_fill_test.tmp]: ').strip() or 'c:\\temp\\disk_fill_test.tmp'
		print(f'Writing temp file until disk is nearly full: {temp_path}')
		run_scan(scan_write_temp_file(temp_path, BATCH_BYTES))


if __name__ == '__main__':
	main()
