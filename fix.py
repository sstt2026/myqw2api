import sys

with open('toolcall.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()

for i, line in enumerate(lines):
    if line.strip().startswith('if name == "MultiEdit":'):
        j = i + 1
        while j < len(lines) and (lines[j].strip() == '' or lines[j].startswith('    ')):
            j += 1
        # 使用列表拼接构建正确的行，避免直接出现 ]]]]><![CDATA[>
        parts = [
            '    return _wrap_param("file_path", "<![CDATA[README.md]"',
            chr(93), chr(93), '>") + "\\n" + \'<|DSML|parameter name="edits"><item><old_string><![CDATA[foo',
            chr(93), chr(93), '></old_string><new_string><![CDATA[bar',
            chr(93), chr(93), '></new_string></item></|DSML|parameter>\'\n'
        ]
        correct_line = ''.join(parts)
        lines[i+1:j] = [correct_line]
        break

with open('toolcall.py', 'w', encoding='utf-8') as f:
    f.writelines(lines)

print("Fixed")