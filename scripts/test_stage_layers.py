import unittest
from PIL import Image
from stage_layers import shutter, opening, floor_frame


class LayerTests(unittest.TestCase):
    def test_symmetry(self):
        for h in [1080, 2160]:
            boxes = [shutter(h, i, 99) for i in range(100)]
            self.assertEqual(boxes[0], (h//2, h//2))
            self.assertTrue(all(a+b == h and a > 0 for a,b in boxes[:-1]))
            self.assertEqual(boxes[-1], (0, h))
            self.assertEqual(boxes, sorted(boxes, reverse=True))

    def test_opening(self):
        label = Image.new("RGBA", (22, 6), "white")
        for i in range(31):
            mask, text = opening((320,180), i, 30, label, label)
            for alpha, backing in zip(text.getchannel("A").tobytes(), mask.getchannel("A").tobytes()):
                if alpha:
                    self.assertEqual(backing, 255)
        self.assertIsNone(mask.getbbox())
        self.assertIsNone(text.getbbox())

    def test_floor(self):
        def frame(i, vy=25):
            return floor_frame((320,180), Image.new("RGBA",(140,60),"white"),
                               (30,110,290,170),(160,vy),.35,i,30,6)
        first, mid, last = [frame(i) for i in [0,15,29]]
        self.assertEqual(mid.getchannel("A").getextrema(), (0,89))
        self.assertLess(last.getbbox()[3], first.getbbox()[3])
        self.assertLess(first.getchannel("A").getextrema()[1],89)
        for f in [first,mid,last]:
            l,t,r,b=f.getbbox()
            self.assertTrue(30 <= l < r <= 290 and 110 <= t < b <= 170)
            self.assertGreater(f.crop((0,b-1,320,b)).getbbox()[2],f.crop((0,t,320,t+1)).getbbox()[2])
        with self.assertRaises(ValueError):
            frame(1,110)


if __name__ == "__main__":
    unittest.main()
