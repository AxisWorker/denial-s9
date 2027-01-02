#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Add Samsung S6E3HA8 (AMB622NP01 / SM-G9650) POC (Pixel Optical Compensation)
flash read/erase/write driver interface to mainline panel-samsung-s6e3ha8.c.

Exposes the exact interface used by Tinnci/panel-calibrator:
  - /sys/class/lcd/panel/poc        (read status; write "7 <addr> <len>" to erase 64KB sectors)
  - /sys/class/lcd/panel/poc_onoff  (0/1 to toggle POC compensation)
  - /sys/class/lcd/panel/poc_mca    (read 15-byte MCA register 0xEC)
  - /dev/poc                        (read/write 536,706-byte POC vector in DDIC SPI flash)

All MIPI-DSI command sequences, delays, and address indices are taken directly
from the stock SM-G9650 (STAR2QLTE CHN Rev14) S6E3HA8_AMB622NP01 device tree.
"""
import sys
from pathlib import Path

POC_INCLUDES = """#include <linux/device.h>
#include <linux/fs.h>
#include <linux/miscdevice.h>
#include <linux/mutex.h>
#include <linux/slab.h>
#include <linux/uaccess.h>
#include <video/mipi_display.h>
"""

POC_STRUCT_FIELDS = """\tbool on;\t\t/* initialised and taking commands */
\tstruct mutex poc_lock;
\tstruct class *lcd_class;
\tstruct device *lcd_dev;
\tstruct miscdevice poc_misc;
\tbool poc_enabled;
\tbool poc_erased;
\tu8 *poc_buf;
"""

POC_CODE = r'''
/* ============================================================================
 * Samsung S6E3HA8 (AMB622NP01 / SM-G9650) POC Flash Calibration Interface
 * Compatible with Tinnci/panel-calibrator (/dev/poc + /sys/class/lcd/panel/poc*)
 * ============================================================================ */
#define S6E3HA8_POC_IMAGE_SIZE		0x83082	/* 536,706 bytes (SM-G9650) */
#define S6E3HA8_POC_SECTOR_SIZE		0x10000	/* 64 KiB (0xD8 block erase) */
#define S6E3HA8_POC_PAGE_SIZE		0x100	/* 256 bytes (0x32 page program) */
#define S6E3HA8_POC_MCA_LEN		15

static int s6e3ha8_dsi_send(struct mipi_dsi_device *dsi, u8 type,
			    const u8 *buf, size_t len, bool lpm)
{
	struct mipi_dsi_msg msg = {
		.channel = dsi->channel,
		.type = type,
		.tx_buf = buf,
		.tx_len = len,
		.flags = lpm ? MIPI_DSI_MSG_USE_LPM : 0,
	};
	ssize_t ret;

	if (!dsi->host || !dsi->host->ops || !dsi->host->ops->transfer)
		return -ENODEV;

	ret = dsi->host->ops->transfer(dsi->host, &msg);
	udelay(20);
	return ret < 0 ? (int)ret : 0;
}

/* Generic Long Write (0x29) in LP mode — matches stock SM-G9650 DTB for POC keys/erase/write */
static int s6e3ha8_dsi_write(struct mipi_dsi_device *dsi, const u8 *buf, size_t len)
{
	return s6e3ha8_dsi_send(dsi, MIPI_DSI_GENERIC_LONG_WRITE, buf, len, true);
}

/* DCS Long Write (0x39) in LP mode — matches stock SM-G9650 DTB for POC read */
static int s6e3ha8_dsi_dcs_lpm(struct mipi_dsi_device *dsi, const u8 *buf, size_t len)
{
	return s6e3ha8_dsi_send(dsi, MIPI_DSI_DCS_LONG_WRITE, buf, len, true);
}

static int s6e3ha8_poc_key_on(struct mipi_dsi_device *dsi)
{
	static const u8 k1[] = { 0xf0, 0x5a, 0x5a };
	static const u8 k2[] = { 0xf1, 0xf1, 0xa2 };
	int ret;

	ret = s6e3ha8_dsi_write(dsi, k1, sizeof(k1));
	if (ret)
		return ret;
	return s6e3ha8_dsi_write(dsi, k2, sizeof(k2));
}

static int s6e3ha8_poc_key_off(struct mipi_dsi_device *dsi)
{
	static const u8 k1[] = { 0xf0, 0xa5, 0xa5 };
	static const u8 k2[] = { 0xf1, 0xa5, 0xa5 };
	int ret;

	ret = s6e3ha8_dsi_write(dsi, k1, sizeof(k1));
	if (ret)
		return ret;
	return s6e3ha8_dsi_write(dsi, k2, sizeof(k2));
}

static int s6e3ha8_poc_read_mca(struct s6e3ha8 *priv, u8 *out)
{
	struct mipi_dsi_device *dsi = priv->dsi;
	static const u8 k_on[]  = { 0xf0, 0x5a, 0x5a };
	static const u8 k_off[] = { 0xf0, 0xa5, 0xa5 };
	int ret;

	if (!priv->on)
		return -EAGAIN;

	ret = s6e3ha8_dsi_write(dsi, k_on, sizeof(k_on));
	if (ret)
		return ret;

	ret = mipi_dsi_dcs_read(dsi, 0xec, out, S6E3HA8_POC_MCA_LEN);
	s6e3ha8_dsi_write(dsi, k_off, sizeof(k_off));
	return ret < 0 ? ret : 0;
}

static int s6e3ha8_poc_set_onoff(struct s6e3ha8 *priv, bool enable)
{
	struct mipi_dsi_device *dsi = priv->dsi;
	static const u8 k_on[]   = { 0xf0, 0x5a, 0x5a };
	static const u8 k_off[]  = { 0xf0, 0xa5, 0xa5 };
	static const u8 g1[]     = { 0xb0, 0x06 };
	static const u8 comp[]   = { 0xb1, 0x01, 0xaf, 0x54, 0x68, 0xcc, 0x78, 0x30, 0xcc, 0x64, 0xff };
	static const u8 g2[]     = { 0xb0, 0x53 };
	static const u8 b8_on[]  = { 0xb8, 0x0f, 0xff };
	static const u8 b8_off[] = { 0xb8, 0x00, 0x00 };
	static const u8 upd[]    = { 0xf7, 0x01 };
	int ret;

	if (!priv->on)
		return -EAGAIN;

	ret = s6e3ha8_dsi_write(dsi, k_on, sizeof(k_on));
	if (ret)
		return ret;
	if (enable) {
		ret |= s6e3ha8_dsi_write(dsi, g1, sizeof(g1));
		ret |= s6e3ha8_dsi_write(dsi, comp, sizeof(comp));
	}
	ret |= s6e3ha8_dsi_write(dsi, g2, sizeof(g2));
	ret |= s6e3ha8_dsi_write(dsi, enable ? b8_on : b8_off, sizeof(b8_on));
	ret |= s6e3ha8_dsi_write(dsi, upd, sizeof(upd));
	ret |= s6e3ha8_dsi_write(dsi, k_off, sizeof(k_off));
	if (!ret)
		priv->poc_enabled = enable;
	return ret;
}

static int s6e3ha8_poc_erase_range(struct s6e3ha8 *priv, u32 start_addr, u32 len)
{
	struct mipi_dsi_device *dsi = priv->dsi;
	static const u8 c0_02[] = { 0xc0, 0x02 };
	static const u8 c0_03[] = { 0xc0, 0x03 };
	static const u8 c0_00[] = { 0xc0, 0x00 };
	static const u8 wren[]  = { 0xc1, 0x00, 0x06, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x04 };
	static const u8 wrsr[]  = { 0xc1, 0x00, 0x01, 0x00, 0x02, 0x00, 0x00, 0x00, 0x00, 0x10, 0x04 };
	u8 erase_cmd[11] = { 0xc1, 0x00, 0xd8, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x18, 0x04 };
	u32 addr, end_addr;
	int ret;

	if (!priv->on)
		return -EAGAIN;
	if (start_addr >= S6E3HA8_POC_IMAGE_SIZE || len == 0 ||
	    start_addr + len > S6E3HA8_POC_IMAGE_SIZE)
		return -EINVAL;

	ret = s6e3ha8_poc_key_on(dsi);
	if (ret)
		return ret;

	/* pre_erase_sector */
	ret = s6e3ha8_dsi_write(dsi, c0_02, sizeof(c0_02));
	if (ret) goto out;
	ret = s6e3ha8_dsi_write(dsi, wren, sizeof(wren));
	if (ret) goto out;
	ret = s6e3ha8_dsi_write(dsi, c0_03, sizeof(c0_03));
	if (ret) goto out;
	usleep_range(1000, 1500);
	ret = s6e3ha8_dsi_write(dsi, wrsr, sizeof(wrsr));
	if (ret) goto out;
	ret = s6e3ha8_dsi_write(dsi, c0_03, sizeof(c0_03));
	if (ret) goto out;
	usleep_range(10000, 11000);

	/* 64KB sector erase loop (0xD8, 1000 ms per sector per stock DTB) */
	addr = start_addr & ~(S6E3HA8_POC_SECTOR_SIZE - 1);
	end_addr = start_addr + len;
	while (addr < end_addr) {
		ret = s6e3ha8_dsi_write(dsi, wren, sizeof(wren));
		if (ret) goto out;
		ret = s6e3ha8_dsi_write(dsi, c0_03, sizeof(c0_03));
		if (ret) goto out;
		usleep_range(1000, 1500);

		erase_cmd[3] = (addr >> 16) & 0xff;
		erase_cmd[4] = (addr >> 8) & 0xff;
		erase_cmd[5] = addr & 0xff;
		ret = s6e3ha8_dsi_write(dsi, erase_cmd, sizeof(erase_cmd));
		if (ret) goto out;
		ret = s6e3ha8_dsi_write(dsi, c0_03, sizeof(c0_03));
		if (ret) goto out;
		msleep(1000);
		addr += S6E3HA8_POC_SECTOR_SIZE;
	}

	priv->poc_erased = true;
out:
	s6e3ha8_dsi_write(dsi, c0_00, sizeof(c0_00));
	s6e3ha8_poc_key_off(dsi);
	return ret;
}

static int s6e3ha8_poc_read_flash(struct s6e3ha8 *priv, u32 start_addr, u8 *buf, u32 len)
{
	struct mipi_dsi_device *dsi = priv->dsi;
	static const u8 c0_02[] = { 0xc0, 0x02 };
	static const u8 c0_03[] = { 0xc0, 0x03 };
	static const u8 c0_00[] = { 0xc0, 0x00 };
	static const u8 wren[]  = { 0xc1, 0x00, 0x06, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01 };
	static const u8 wrsr[]  = { 0xc1, 0x00, 0x01, 0x00, 0x02, 0x00, 0x00, 0x00, 0x00, 0x10 };
	static const u8 g_pos[] = { 0xb0, 0x0d };
	u8 rd_cmd[12] = { 0xc1, 0x00, 0x6b, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x01 };
	u32 i;
	int ret;

	if (!priv->on)
		return -EAGAIN;

	ret = s6e3ha8_poc_key_on(dsi);
	if (ret)
		return ret;

	ret = s6e3ha8_dsi_dcs_lpm(dsi, c0_02, sizeof(c0_02));
	if (ret) goto out;
	ret = s6e3ha8_dsi_dcs_lpm(dsi, wren, sizeof(wren));
	if (ret) goto out;
	ret = s6e3ha8_dsi_dcs_lpm(dsi, c0_03, sizeof(c0_03));
	if (ret) goto out;
	usleep_range(1000, 1500);
	ret = s6e3ha8_dsi_dcs_lpm(dsi, wrsr, sizeof(wrsr));
	if (ret) goto out;
	ret = s6e3ha8_dsi_dcs_lpm(dsi, c0_03, sizeof(c0_03));
	if (ret) goto out;
	msleep(30);

	for (i = 0; i < len; i++) {
		u32 addr = start_addr + i;
		rd_cmd[6] = (addr >> 16) & 0xff;
		rd_cmd[7] = (addr >> 8) & 0xff;
		rd_cmd[8] = addr & 0xff;
		ret = s6e3ha8_dsi_dcs_lpm(dsi, rd_cmd, sizeof(rd_cmd));
		if (ret) goto out;
		ret = s6e3ha8_dsi_dcs_lpm(dsi, c0_03, sizeof(c0_03));
		if (ret) goto out;
		usleep_range(250, 300);
		ret = s6e3ha8_dsi_write(dsi, g_pos, sizeof(g_pos));
		if (ret) goto out;
		ret = mipi_dsi_dcs_read(dsi, 0xec, &buf[i], 1);
		if (ret < 0) goto out;
		ret = 0;
	}
out:
	s6e3ha8_dsi_dcs_lpm(dsi, c0_00, sizeof(c0_00));
	s6e3ha8_poc_key_off(dsi);
	return ret;
}

static int s6e3ha8_poc_write_flash(struct s6e3ha8 *priv, u32 start_addr, const u8 *buf, u32 len)
{
	struct mipi_dsi_device *dsi = priv->dsi;
	static const u8 c0_02[] = { 0xc0, 0x02 };
	static const u8 c0_03[] = { 0xc0, 0x03 };
	static const u8 c0_00[] = { 0xc0, 0x00 };
	static const u8 wren[]  = { 0xc1, 0x00, 0x06, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x04 };
	static const u8 wrsr[]  = { 0xc1, 0x00, 0x01, 0x00, 0x02, 0x00, 0x00, 0x00, 0x00, 0x10, 0x04 };
	u8 add_cmd[11] = { 0xc1, 0x00, 0x32, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x40, 0x04 };
	u8 end_cmd[11] = { 0xc1, 0x00, 0x32, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x80, 0x04 };
	u8 data_cmd[2] = { 0xc1, 0x00 };
	u32 pos = 0;
	int ret;

	if (!priv->on)
		return -EAGAIN;
	if (!priv->poc_erased)
		return -EPERM;

	ret = s6e3ha8_poc_key_on(dsi);
	if (ret)
		return ret;

	/* pre_write */
	ret = s6e3ha8_dsi_write(dsi, c0_02, sizeof(c0_02));
	if (ret) goto out;
	ret = s6e3ha8_dsi_write(dsi, wren, sizeof(wren));
	if (ret) goto out;
	ret = s6e3ha8_dsi_write(dsi, c0_03, sizeof(c0_03));
	if (ret) goto out;
	usleep_range(1000, 1500);
	ret = s6e3ha8_dsi_write(dsi, wrsr, sizeof(wrsr));
	if (ret) goto out;
	ret = s6e3ha8_dsi_write(dsi, c0_03, sizeof(c0_03));
	if (ret) goto out;
	msleep(30);

	while (pos < len) {
		u32 addr = start_addr + pos;
		u32 chunk = min_t(u32, S6E3HA8_POC_PAGE_SIZE - (addr & (S6E3HA8_POC_PAGE_SIZE - 1)), len - pos);
		u32 j;

		/* write_loop_start */
		ret = s6e3ha8_dsi_write(dsi, wren, sizeof(wren));
		if (ret) goto out;
		ret = s6e3ha8_dsi_write(dsi, c0_03, sizeof(c0_03));
		if (ret) goto out;

		/* write_loop_data_add */
		add_cmd[6] = (addr >> 16) & 0xff;
		add_cmd[7] = (addr >> 8) & 0xff;
		add_cmd[8] = addr & 0xff;
		ret = s6e3ha8_dsi_write(dsi, add_cmd, sizeof(add_cmd));
		if (ret) goto out;

		for (j = 0; j < chunk; j++) {
			data_cmd[1] = buf[pos + j];
			ret = s6e3ha8_dsi_write(dsi, data_cmd, sizeof(data_cmd));
			if (ret) goto out;
			ret = s6e3ha8_dsi_write(dsi, c0_03, sizeof(c0_03));
			if (ret) goto out;
			udelay(10);
		}

		/* write_loop_end */
		end_cmd[6] = (addr >> 16) & 0xff;
		end_cmd[7] = (addr >> 8) & 0xff;
		end_cmd[8] = addr & 0xff;
		ret = s6e3ha8_dsi_write(dsi, end_cmd, sizeof(end_cmd));
		if (ret) goto out;
		usleep_range(4000, 4500);

		pos += chunk;
	}
out:
	s6e3ha8_dsi_write(dsi, c0_00, sizeof(c0_00));
	s6e3ha8_poc_key_off(dsi);
	return ret;
}

static ssize_t poc_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct s6e3ha8 *priv = dev_get_drvdata(dev);
	return sysfs_emit(buf, "%d %u %d\n", priv->poc_enabled ? 1 : 0,
			  S6E3HA8_POC_IMAGE_SIZE, priv->poc_erased ? 1 : 0);
}

static ssize_t poc_store(struct device *dev, struct device_attribute *attr,
			 const char *buf, size_t count)
{
	struct s6e3ha8 *priv = dev_get_drvdata(dev);
	unsigned int op = 0, addr = 0, len = 0;
	int n, ret = 0;

	n = sscanf(buf, "%u %u %u", &op, &addr, &len);
	if (n < 1)
		return -EINVAL;

	mutex_lock(&priv->poc_lock);
	if (op == 7) {
		if (n < 3)
			len = S6E3HA8_POC_IMAGE_SIZE;
		ret = s6e3ha8_poc_erase_range(priv, addr, len);
	} else if (op == 0) {
		priv->poc_erased = false;
	} else {
		ret = -EINVAL;
	}
	mutex_unlock(&priv->poc_lock);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(poc);

static ssize_t poc_onoff_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct s6e3ha8 *priv = dev_get_drvdata(dev);
	return sysfs_emit(buf, "%d\n", priv->poc_enabled ? 1 : 0);
}

static ssize_t poc_onoff_store(struct device *dev, struct device_attribute *attr,
			       const char *buf, size_t count)
{
	struct s6e3ha8 *priv = dev_get_drvdata(dev);
	bool en;
	int ret;

	ret = kstrtobool(buf, &en);
	if (ret)
		return ret;
	mutex_lock(&priv->poc_lock);
	ret = s6e3ha8_poc_set_onoff(priv, en);
	mutex_unlock(&priv->poc_lock);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(poc_onoff);

static ssize_t poc_mca_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct s6e3ha8 *priv = dev_get_drvdata(dev);
	u8 mca[S6E3HA8_POC_MCA_LEN] = { 0 };
	int ret, i, off = 0;

	mutex_lock(&priv->poc_lock);
	ret = s6e3ha8_poc_read_mca(priv, mca);
	mutex_unlock(&priv->poc_lock);
	if (ret)
		return ret;

	for (i = 0; i < S6E3HA8_POC_MCA_LEN; i++)
		off += sysfs_emit_at(buf, off, "%02x%s", mca[i],
				     i == S6E3HA8_POC_MCA_LEN - 1 ? "\n" : " ");
	return off;
}
static DEVICE_ATTR_RO(poc_mca);

static struct attribute *s6e3ha8_poc_attrs[] = {
	&dev_attr_poc.attr,
	&dev_attr_poc_onoff.attr,
	&dev_attr_poc_mca.attr,
	NULL,
};
ATTRIBUTE_GROUPS(s6e3ha8_poc);

static ssize_t s6e3ha8_poc_dev_read(struct file *file, char __user *ubuf,
				    size_t count, loff_t *ppos)
{
	struct s6e3ha8 *priv = container_of(file->private_data, struct s6e3ha8, poc_misc);
	u32 chunk;
	int ret;

	if (*ppos >= S6E3HA8_POC_IMAGE_SIZE)
		return 0;
	chunk = min_t(size_t, count, min_t(size_t, 4096, S6E3HA8_POC_IMAGE_SIZE - *ppos));
	mutex_lock(&priv->poc_lock);
	ret = s6e3ha8_poc_read_flash(priv, (u32)*ppos, priv->poc_buf, chunk);
	if (!ret && copy_to_user(ubuf, priv->poc_buf, chunk))
		ret = -EFAULT;
	mutex_unlock(&priv->poc_lock);
	if (ret)
		return ret;
	*ppos += chunk;
	return chunk;
}

static ssize_t s6e3ha8_poc_dev_write(struct file *file, const char __user *ubuf,
				     size_t count, loff_t *ppos)
{
	struct s6e3ha8 *priv = container_of(file->private_data, struct s6e3ha8, poc_misc);
	u32 chunk;
	int ret;

	if (*ppos >= S6E3HA8_POC_IMAGE_SIZE || *ppos + count > S6E3HA8_POC_IMAGE_SIZE)
		return -ENOSPC;
	chunk = min_t(size_t, count, 4096);
	mutex_lock(&priv->poc_lock);
	if (copy_from_user(priv->poc_buf, ubuf, chunk)) {
		mutex_unlock(&priv->poc_lock);
		return -EFAULT;
	}
	ret = s6e3ha8_poc_write_flash(priv, (u32)*ppos, priv->poc_buf, chunk);
	mutex_unlock(&priv->poc_lock);
	if (ret)
		return ret;
	*ppos += chunk;
	return chunk;
}

static const struct file_operations s6e3ha8_poc_fops = {
	.owner = THIS_MODULE,
	.read = s6e3ha8_poc_dev_read,
	.write = s6e3ha8_poc_dev_write,
	.llseek = default_llseek,
};

static void s6e3ha8_poc_init(struct s6e3ha8 *priv)
{
	mutex_init(&priv->poc_lock);
	priv->poc_buf = devm_kzalloc(&priv->dsi->dev, 4096, GFP_KERNEL);
	if (!priv->poc_buf)
		return;

	priv->lcd_class = class_create("lcd");
	if (!IS_ERR(priv->lcd_class)) {
		priv->lcd_dev = device_create_with_groups(priv->lcd_class, &priv->dsi->dev,
							  MKDEV(0, 0), priv,
							  s6e3ha8_poc_groups, "panel");
		if (IS_ERR(priv->lcd_dev))
			priv->lcd_dev = NULL;
	} else {
		priv->lcd_class = NULL;
	}

	priv->poc_misc.minor = MISC_DYNAMIC_MINOR;
	priv->poc_misc.name = "poc";
	priv->poc_misc.fops = &s6e3ha8_poc_fops;
	priv->poc_misc.mode = 0600;
	if (misc_register(&priv->poc_misc))
		dev_warn(&priv->dsi->dev, "s6e3ha8: failed to register /dev/poc\n");
}

static void s6e3ha8_poc_exit(struct s6e3ha8 *priv)
{
	misc_deregister(&priv->poc_misc);
	if (priv->lcd_dev)
		device_destroy(priv->lcd_class, MKDEV(0, 0));
	if (priv->lcd_class)
		class_destroy(priv->lcd_class);
}
'''

def main():
    src_root = Path(sys.argv[1])
    path = src_root / "drivers/gpu/drm/panel/panel-samsung-s6e3ha8.c"
    s = path.read_text()
    if "S6E3HA8_POC_IMAGE_SIZE" in s:
        print("panel-samsung-s6e3ha8.c: POC driver already patched")
        return

    s = s.replace("#include <linux/regulator/consumer.h>\n",
                  "#include <linux/regulator/consumer.h>\n" + POC_INCLUDES, 1)
    s = s.replace("\tbool on;\t\t/* initialised and taking commands */\n",
                  POC_STRUCT_FIELDS, 1)
    s = s.replace("static inline\nstruct s6e3ha8 *to_s6e3ha8_amb577px01_wqhd",
                  "static void s6e3ha8_poc_init(struct s6e3ha8 *priv);\n\nstatic inline\nstruct s6e3ha8 *to_s6e3ha8_amb577px01_wqhd", 1)
    anchor_probe = "\tret = mipi_dsi_attach(dsi);\n\tif (ret < 0) {\n\t\tdev_err(dev, \"Failed to attach to DSI host: %d\\n\", ret);\n\t\tdrm_panel_remove(&priv->panel);\n\t\treturn ret;\n\t}\n\n\treturn 0;"
    assert anchor_probe in s, "probe anchor not found!"
    s = s.replace(anchor_probe,
                  anchor_probe.replace("\treturn 0;", "\ts6e3ha8_poc_init(priv);\n\treturn 0;"), 1)

    anchor_remove = "static void s6e3ha8_amb577px01_wqhd_remove(struct mipi_dsi_device *dsi)\n{\n\tstruct s6e3ha8 *priv = mipi_dsi_get_drvdata(dsi);\n\tint ret;\n"
    assert anchor_remove in s, "remove anchor not found!"
    s = s.replace(anchor_remove,
                  POC_CODE + "\n" + anchor_remove + "\n\ts6e3ha8_poc_exit(priv);\n", 1)

    path.write_text(s)
    print("panel-samsung-s6e3ha8.c: S6E3HA8 POC calibration driver added!")

if __name__ == "__main__":
    main()
